/**
 * 全基因组功能图谱参数校验工具，与后端 GenomeMapRenderRequest 范围保持一致。
 */
export const GENOME_MAP_MAX_LABELS_MIN = 6
export const GENOME_MAP_MAX_LABELS_MAX = 120

export type MaxLabelsValidationResult =
  | { valid: true; value: number }
  | { valid: false }

/**
 * 校验“最大关键标注数”输入，拒绝空值/非数值及超出 [6, 120] 区间的值，避免触发后端 422。
 */
export function validateMaxLabelsInput(raw: unknown): MaxLabelsValidationResult {
  if (raw === '' || raw === null || raw === undefined || typeof raw === 'boolean') {
    return { valid: false }
  }
  const num = Number(raw)
  if (!Number.isFinite(num) || !Number.isInteger(num)) {
    return { valid: false }
  }
  if (num < GENOME_MAP_MAX_LABELS_MIN || num > GENOME_MAP_MAX_LABELS_MAX) {
    return { valid: false }
  }
  return { valid: true, value: num }
}
