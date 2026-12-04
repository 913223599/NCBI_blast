/**
 * 效价统一科学计数法展示工具。
 *
 * 实验室录入的效价可能是 `8800000000`、`8.8e9`、`8.8x10^9` 等混合写法，
 * 展示层统一收敛为 `8.8E+9` 形式（大写 E、显式指数符号），
 * 避免长串零占据卡片与表格宽度。
 */

/** 纯数字（可含正负号、小数、e/E 指数） */
const PLAIN_NUMERIC_RE = /^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/
/** 已是 `8.8x10^9` / `8.8×10^9` / `8.8*10^9` / `8.8E+9` 写法 */
const SCI_TEXT_RE =
  /^([+-]?\d+(?:\.\d+)?)\s*(?:[x×*]\s*10\s*(?:\^|\*\*)?|[eE])\s*([+-]?\d+)$/

/** 超过该绝对值改用科学计数法，避免 8800 这类常规读数被折叠 */
const SCI_THRESHOLD = 10000

function normalizeMantissa(raw: string): string {
  const num = Number(raw)
  if (!Number.isFinite(num)) return raw
  return String(num)
}

/** 指数统一为显式符号形式：`9` -> `+9`，`-3` -> `-3` */
function formatExponent(raw: string): string {
  const num = Number(raw)
  if (!Number.isFinite(num)) return raw.startsWith('+') ? raw.slice(1) : raw
  const exp = Math.trunc(num)
  return exp >= 0 ? `+${exp}` : String(exp)
}

/**
 * 将数值型效价格式化为科学计数法字符串（形如 `3.82E+11`）。
 * 无法解析为数值时原样返回（如 `-`、`未测定`、区间文本）。
 */
export function formatTiterScientific(value: unknown): string {
  const raw = String(value ?? '').trim()
  if (!raw) return ''

  const sciMatch = SCI_TEXT_RE.exec(raw)
  if (sciMatch) {
    return `${normalizeMantissa(sciMatch[1] ?? '')}E${formatExponent(sciMatch[2] ?? '')}`
  }

  const compact = raw.replace(/,/g, '')
  if (!PLAIN_NUMERIC_RE.test(compact)) return raw

  const num = Number(compact)
  if (!Number.isFinite(num)) return raw
  if (Math.abs(num) < SCI_THRESHOLD) return raw

  const [mantissa, exponent] = num.toExponential().split('e')
  return `${normalizeMantissa(mantissa ?? '')}E${formatExponent(exponent ?? '0')}`
}

/** 效价文本 + 单位，空值回落为 `-`。 */
export function formatTiterWithUnit(value: unknown, unit?: unknown): string {
  const text = formatTiterScientific(value)
  if (!text) return '-'
  const unitText = String(unit ?? '').trim()
  if (!unitText || text.toLowerCase().includes(unitText.toLowerCase())) return text
  return `${text} ${unitText}`
}
