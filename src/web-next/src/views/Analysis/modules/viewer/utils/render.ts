// -*- coding: utf-8 -*-
/**
 * 序列可视化几何与生物学配色兼容层 (薄转发层，内核收口至 utils/genomeTrackKernel.ts)
 */
import {
  FUNCTIONAL_CATEGORIES,
  bpToAngle,
  buildCircularArcPath,
  buildLinearArrowPath,
  formatLength,
  formatTickLabel,
  getFeatureColor,
  inferCategoryFromText,
  isHypotheticalName,
  polarToCartesian,
} from '../../../../../utils/genomeTrackKernel'

export interface ColorScheme {
  primary: string
  hover: string
  bg: string
}

export interface ViewerRenderFeature {
  start: number
  end: number
  strand?: string | number
  labelLevel?: number
}

export {
  FUNCTIONAL_CATEGORIES,
  formatLength,
  formatTickLabel,
  getFeatureColor,
  inferCategoryFromText,
  isHypotheticalName,
  polarToCartesian,
}

export function getCircularPath(f: ViewerRenderFeature, sequenceLength: number, bounds: { innerR: number; outerR: number }): string {
  if (!sequenceLength || !bounds) return ''
  return buildCircularArcPath({
    startBp: f.start,
    endBp: f.end,
    totalLen: sequenceLength,
    innerR: bounds.innerR,
    outerR: bounds.outerR,
    strand: f.strand ?? '+',
    withArrow: true,
    minDegForArrow: 0.5,
    maxArrowDeg: 2.5,
    arrowRatio: 0.35,
  })
}

export function getLinearPath(f: ViewerRenderFeature, sequenceLength: number, linearWidth: number, bounds: { linearY: number; rowHeight: number }): string {
  if (!sequenceLength || !bounds) return ''
  return buildLinearArrowPath({
    x1: (f.start / sequenceLength) * linearWidth,
    x2: (f.end / sequenceLength) * linearWidth,
    yTop: bounds.linearY,
    yBot: bounds.linearY + bounds.rowHeight,
    strand: f.strand ?? '+',
    minWidthForArrow: 3,
    maxArrowWidth: 8,
    arrowRatio: 0.35,
  })
}

export function getEnzymeCircularLabel(f: ViewerRenderFeature, sequenceLength: number, baseRadius: number, absoluteOuterBound = 0) {
  if (!sequenceLength) return null
  const angle = bpToAngle((f.start + f.end) / 2, sequenceLength)
  const r1 = baseRadius + 8
  const safeOuterRadius = absoluteOuterBound > 0 ? absoluteOuterBound : baseRadius + 110
  const r2 = baseRadius + Math.max(safeOuterRadius - baseRadius, 36) + (f.labelLevel || 0) * 14
  const p1 = polarToCartesian(0, 0, r1, angle)
  const p2 = polarToCartesian(0, 0, r2, angle)
  const isRightHalf = angle <= 180
  const p3x = p2.x + (isRightHalf ? 14 : -14)
  return {
    line: `M ${p1.x} ${p1.y} L ${p2.x} ${p2.y} L ${p3x} ${p2.y}`,
    textX: p3x + (isRightHalf ? 4 : -4),
    textY: p2.y,
    angle: 0,
    anchor: isRightHalf ? 'start' : 'end',
  }
}

export function getEnzymeLinearLabel(f: ViewerRenderFeature, sequenceLength: number, linearWidth: number) {
  if (!sequenceLength) return null
  const x = ((f.start + f.end) / 2 / sequenceLength) * linearWidth
  const yTop = -35 - (f.labelLevel || 0) * 14
  return { line: `M ${x} 0 L ${x} ${yTop}`, textX: x, textY: yTop - 4 }
}
