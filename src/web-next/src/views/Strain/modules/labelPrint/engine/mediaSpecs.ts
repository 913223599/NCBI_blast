/**
 * 耗材规格管理中心 (Media Specifications & Print Settings)
 * 严格按 203 DPI (8 dots/mm) 换算物理尺寸与点阵。
 */
import type { LabelSpecConfig } from '../../../../../bridge/domains/biobankLabelPrint'
import { createLogger } from '../../../../../utils/logger'

const log = createLogger('LabelMediaSpecs')

const CUSTOM_SPECS_KEY = 'zebra_custom_media_specs'
const PRINT_SETTINGS_KEY = 'zebra_print_settings'

export const LABEL_DPI = 203
export const DOTS_PER_MM = 8

export interface MediaSpecPreset {
  id: string
  name: string
  width_mm: number
  height_mm: number
  columns: number
  col_gap_mm: number
  row_gap_mm: number
  is_combo?: boolean
  body_width_mm?: number
  cap_diameter_mm?: number
  is_custom: boolean
}

export interface ComputedMediaSpec extends Omit<LabelSpecConfig, 'id' | 'name'>, MediaSpecPreset {
  dpi: number
  dots_per_mm: number
  label_width_dots: number
  label_height_dots: number
  single_width_dots: number
  single_height_dots: number
  col_gap_dots: number
  row_gap_dots: number
  total_width_dots: number
  col2_x_offset_dots: number
  body_width_dots: number
  cap_diameter_dots: number
}

export interface StoredPrintSettings {
  offsetX: number
  offsetY: number
  darkness: number
  speed: number
  printerName: string
  templateId: string
  mediaSpecId: string
}

export const BUILTIN_MEDIA_SPECS: MediaSpecPreset[] = [
  {
    id: 'dual_30x15_g2',
    name: '双列 30x15mm (间距 2mm) [2mL 冻存管标准]',
    width_mm: 30,
    height_mm: 15,
    columns: 2,
    col_gap_mm: 2,
    row_gap_mm: 2,
    is_combo: false,
    is_custom: false,
  },
  {
    id: 'tht_163_499_dual',
    name: '双列 35x13mm [贝迪 THT-163-499: 管身23x13mm + 顶盖Ø9.5mm]',
    width_mm: 35,
    height_mm: 13,
    columns: 2,
    col_gap_mm: 3,
    row_gap_mm: 3,
    is_combo: true,
    body_width_mm: 23,
    cap_diameter_mm: 9.5,
    is_custom: false,
  },
  {
    id: 'tht_163_499_single',
    name: '单列 35x13mm [贝迪 THT-163-499 连体]',
    width_mm: 35,
    height_mm: 13,
    columns: 1,
    col_gap_mm: 0,
    row_gap_mm: 3,
    is_combo: true,
    body_width_mm: 23,
    cap_diameter_mm: 9.5,
    is_custom: false,
  },
  {
    id: 'dual_25x15_g2',
    name: '双列 25x15mm (间距 2mm) [微量管/PCR管]',
    width_mm: 25,
    height_mm: 15,
    columns: 2,
    col_gap_mm: 2,
    row_gap_mm: 2,
    is_combo: false,
    is_custom: false,
  },
  {
    id: 'single_40x30',
    name: '单列 40x30mm [标准试剂瓶/盒贴]',
    width_mm: 40,
    height_mm: 30,
    columns: 1,
    col_gap_mm: 0,
    row_gap_mm: 2,
    is_combo: false,
    is_custom: false,
  },
  {
    id: 'single_50x25',
    name: '单列 50x25mm [冻存盒侧贴/周转标签]',
    width_mm: 50,
    height_mm: 25,
    columns: 1,
    col_gap_mm: 0,
    row_gap_mm: 2,
    is_combo: false,
    is_custom: false,
  },
  {
    id: 'single_60x40',
    name: '单列 60x40mm [外箱大标签]',
    width_mm: 60,
    height_mm: 40,
    columns: 1,
    col_gap_mm: 0,
    row_gap_mm: 3,
    is_combo: false,
    is_custom: false,
  },
]

export const DEFAULT_PRINT_SETTINGS: StoredPrintSettings = {
  offsetX: 0,
  offsetY: 0,
  darkness: 15,
  speed: 3,
  printerName: '',
  templateId: 'cryovial_2ml_dm',
  mediaSpecId: 'dual_30x15_g2',
}

export function loadStoredPrintSettings(): StoredPrintSettings {
  if (typeof localStorage === 'undefined') {
    return { ...DEFAULT_PRINT_SETTINGS }
  }
  try {
    const raw = localStorage.getItem(PRINT_SETTINGS_KEY)
    if (!raw) return { ...DEFAULT_PRINT_SETTINGS }
    const parsed = JSON.parse(raw) as Partial<StoredPrintSettings>
    return {
      offsetX: Number.isFinite(parsed.offsetX) ? Math.round(Number(parsed.offsetX)) : 0,
      offsetY: Number.isFinite(parsed.offsetY) ? Math.round(Number(parsed.offsetY)) : 0,
      darkness: Number.isFinite(parsed.darkness)
        ? Math.min(30, Math.max(0, Math.round(Number(parsed.darkness))))
        : 15,
      speed: Number.isFinite(parsed.speed)
        ? Math.min(8, Math.max(1, Math.round(Number(parsed.speed))))
        : 3,
      printerName: typeof parsed.printerName === 'string' ? parsed.printerName : '',
      templateId: typeof parsed.templateId === 'string' && parsed.templateId ? parsed.templateId : 'cryovial_2ml_dm',
      mediaSpecId: typeof parsed.mediaSpecId === 'string' && parsed.mediaSpecId ? parsed.mediaSpecId : 'dual_30x15_g2',
    }
  } catch (err) {
    log.debug('读取打印参数缓存失败，已使用默认值', err)
    return { ...DEFAULT_PRINT_SETTINGS }
  }
}

export function saveStoredPrintSettings(patch: Partial<StoredPrintSettings>): StoredPrintSettings {
  const merged: StoredPrintSettings = {
    ...loadStoredPrintSettings(),
    ...patch,
  }
  if (typeof localStorage !== 'undefined') {
    try {
      localStorage.setItem(PRINT_SETTINGS_KEY, JSON.stringify(merged))
    } catch (err) {
      log.debug('保存打印参数缓存失败', err)
    }
  }
  return merged
}

export function loadAllMediaSpecs(): MediaSpecPreset[] {
  const specs: MediaSpecPreset[] = BUILTIN_MEDIA_SPECS.map((s) => ({ ...s }))
  if (typeof localStorage === 'undefined') return specs
  try {
    const raw = localStorage.getItem(CUSTOM_SPECS_KEY)
    if (!raw) return specs
    const customList = JSON.parse(raw) as unknown
    if (Array.isArray(customList)) {
      for (const item of customList) {
        if (item && typeof item === 'object' && typeof (item as MediaSpecPreset).id === 'string') {
          const typed = item as MediaSpecPreset
          if (!specs.some((s) => s.id === typed.id)) {
            specs.push({ ...typed, is_custom: true })
          }
        }
      }
    }
  } catch (err) {
    log.debug('读取自定义耗材规格失败', err)
  }
  return specs
}

export function saveCustomMediaSpecs(specs: MediaSpecPreset[]): void {
  if (typeof localStorage === 'undefined') return
  try {
    const customOnly = specs.filter((s) => s.is_custom)
    localStorage.setItem(CUSTOM_SPECS_KEY, JSON.stringify(customOnly))
  } catch (err) {
    log.debug('保存自定义耗材规格失败', err)
  }
}

export function computeLabelSpecDots(
  preset: MediaSpecPreset,
  settings?: Partial<StoredPrintSettings>
): ComputedMediaSpec {
  const dotsW = Math.round(preset.width_mm * DOTS_PER_MM)
  const dotsH = Math.round(preset.height_mm * DOTS_PER_MM)
  const gapDots = Math.round((preset.col_gap_mm || 0) * DOTS_PER_MM)
  const rowGapDots = Math.round((preset.row_gap_mm || 0) * DOTS_PER_MM)
  const cols = Math.max(1, Math.min(3, Math.round(preset.columns || 2)))
  const totalWDots = cols <= 1 ? dotsW : dotsW * cols + gapDots * Math.max(0, cols - 1)
  const currentSettings = { ...loadStoredPrintSettings(), ...settings }

  return {
    ...preset,
    dpi: LABEL_DPI,
    dpmm: DOTS_PER_MM,
    dots_per_mm: DOTS_PER_MM,
    columns: cols,
    single_width_mm: preset.width_mm,
    single_height_mm: preset.height_mm,
    label_width_dots: dotsW,
    label_height_dots: dotsH,
    single_width_dots: dotsW,
    single_height_dots: dotsH,
    col_gap_dots: gapDots,
    row_gap_dots: rowGapDots,
    total_width_dots: totalWDots,
    col2_x_offset_dots: dotsW + gapDots,
    offset_x_dots: Math.round(currentSettings.offsetX || 0),
    offset_y_dots: Math.round(currentSettings.offsetY || 0),
    darkness: Math.round(currentSettings.darkness ?? 15),
    speed: Math.round(currentSettings.speed ?? 3),
    body_width_dots: Math.round((preset.body_width_mm || 23) * DOTS_PER_MM),
    cap_diameter_dots: Math.round((preset.cap_diameter_mm || 9.5) * DOTS_PER_MM),
  }
}
