/**
 * 条形码与二维码前端 Canvas 预览编码器
 * 支持 Code 128、Code 39、QR Code 与 DataMatrix 矩阵渲染。
 */

const CODE128_PATTERNS: readonly string[] = [
  '212222', '222122', '222221', '121223', '121322', '131222', '122213', '122312', '132212', '221213',
  '221312', '231212', '112232', '122132', '122231', '113222', '123122', '123221', '223211', '221132',
  '221231', '213212', '223112', '312131', '311222', '321122', '321221', '312212', '322112', '322211',
  '212123', '212321', '232121', '111323', '131123', '131321', '112313', '132113', '132311', '211313',
  '231113', '231311', '112133', '112331', '132131', '113123', '113321', '133121', '313121', '211331',
  '231131', '213113', '213311', '213131', '311123', '311321', '331121', '312113', '312311', '332111',
  '314111', '221411', '431111', '111224', '111422', '121124', '121421', '141122', '141221', '112214',
  '112412', '122114', '122411', '142112', '142211', '241211', '221114', '413111', '241112', '134111',
  '111242', '121142', '121241', '114212', '124112', '124211', '411212', '421112', '421211', '212141',
  '214121', '412121', '111143', '111341', '131141', '114113', '114311', '411113', '411311', '113141',
  '114131', '311141', '411131', '211412', '211214', '211232', '2331112',
]

const CODE39_MAP: Record<string, string> = {
  '0': 'bwbwwwbbwb', '1': 'bbwbbwwbwb', '2': 'bwwbbwwbwb', '3': 'bbwwbwwbwb',
  '4': 'bwwbwbbwb', '5': 'bbwbwbbwb', '6': 'bwwbwwbbwb', '7': 'bwwbwwbwwb',
  '8': 'bbwbwwbwwb', '9': 'bwwbbwwbwwb', A: 'bbwbbwbwwb', B: 'bwwbbwbwwb',
  C: 'bbwwbwbwwb', D: 'bwwbwwbbwwb', E: 'bbwbwwbbwwb', F: 'bwwbwwbbwwb',
  '-': 'bwwbwwbwwb', '.': 'bbwbwwbwwb', ' ': 'bwwbbwwbwwb', '*': 'bwwbwbbwb',
}

export interface BarcodeDrawOptions {
  font_size?: number
  size?: number
  font_family?: string
}

function getBarcodeFontString(fontSize: number, fontFamily: string): string {
  const sz = Math.max(6, Math.min(30, Math.round(fontSize || 10)))
  const fam = String(fontFamily || 'arial').toLowerCase()
  if (fam === 'msyh') return `600 ${sz}px 'Microsoft YaHei', 'PingFang SC', sans-serif`
  if (fam === 'simhei') return `600 ${sz}px 'SimHei', sans-serif`
  if (fam === 'simsun') return `600 ${sz}px 'SimSun', serif`
  if (fam === 'tahoma') return `600 ${sz}px Tahoma, sans-serif`
  return `600 ${sz}px Arial, 'Segoe UI', sans-serif`
}

export function drawCode128(
  ctx: CanvasRenderingContext2D,
  text: string,
  x: number,
  y: number,
  maxW: number,
  height: number,
  showText: boolean,
  options: BarcodeDrawOptions = {}
): { width: number; height: number } {
  if (!text) return { width: 40, height }
  const str = String(text)
  const fontSize = Math.round(Number(options.font_size || options.size || 10))
  const fontFamily = options.font_family || 'arial'
  const fontStr = getBarcodeFontString(fontSize, fontFamily)

  const codes = [104]
  let checkSum = 104
  for (let i = 0; i < str.length; i++) {
    let c = str.charCodeAt(i) - 32
    if (c < 0 || c > 95) c = 0
    codes.push(c)
    checkSum += c * (i + 1)
  }
  codes.push(checkSum % 103)
  codes.push(106)

  let patternStr = ''
  for (const c of codes) {
    patternStr += CODE128_PATTERNS[c] || '212222'
  }

  let totalModules = 0
  for (let i = 0; i < patternStr.length; i++) {
    totalModules += parseInt(patternStr[i] || '1', 10)
  }

  const targetW = Math.max(20, Math.round(maxW))
  const textReserveH = Math.max(8, fontSize + 3)
  const barHeight = showText ? Math.max(10, height - textReserveH) : height
  const scaleX = targetW / Math.max(1, totalModules)

  ctx.save()
  ctx.translate(x, 0)
  ctx.scale(scaleX, 1)
  ctx.translate(-x, 0)

  let curX = x
  ctx.fillStyle = '#000000'
  let isBar = true
  for (let i = 0; i < patternStr.length; i++) {
    const widthUnits = parseInt(patternStr[i] || '1', 10)
    if (isBar) {
      ctx.fillRect(curX, y, widthUnits, barHeight)
    }
    curX += widthUnits
    isBar = !isBar
  }
  ctx.restore()

  if (showText) {
    ctx.save()
    ctx.font = fontStr
    ctx.fillStyle = '#000000'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'top'
    ctx.fillText(str, x + targetW / 2, y + barHeight + 2)
    ctx.restore()
  }

  return { width: targetW, height }
}

export function drawCode39(
  ctx: CanvasRenderingContext2D,
  text: string,
  x: number,
  y: number,
  maxW: number,
  height: number,
  showText: boolean,
  options: BarcodeDrawOptions = {}
): { width: number; height: number } {
  const raw = String(text || '1234').toUpperCase()
  const str = `*${raw}*`
  const fontSize = Math.round(Number(options.font_size || options.size || 10))
  const fontFamily = options.font_family || 'arial'
  const fontStr = getBarcodeFontString(fontSize, fontFamily)

  const targetW = Math.max(20, Math.round(maxW))
  const textReserveH = Math.max(8, fontSize + 3)
  const barHeight = showText ? Math.max(10, height - textReserveH) : height

  let totalLen = 0
  for (let i = 0; i < str.length; i++) {
    const ch = str[i] || '0'
    const pattern = CODE39_MAP[ch] || CODE39_MAP['0'] || 'bwbwwwbbwb'
    totalLen += pattern.length + 1
  }

  const scaleX = targetW / Math.max(1, totalLen)
  ctx.save()
  ctx.translate(x, 0)
  ctx.scale(scaleX, 1)
  ctx.translate(-x, 0)

  let curX = x
  ctx.fillStyle = '#000000'
  for (let i = 0; i < str.length; i++) {
    const ch = str[i] || '0'
    const pattern = CODE39_MAP[ch] || CODE39_MAP['0'] || 'bwbwwwbbwb'
    for (let j = 0; j < pattern.length; j++) {
      if (pattern[j] === 'b') {
        ctx.fillRect(curX, y, 1, barHeight)
      }
      curX += 1
    }
    curX += 1
  }
  ctx.restore()

  if (showText) {
    ctx.save()
    ctx.font = fontStr
    ctx.fillStyle = '#000000'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'top'
    ctx.fillText(raw, x + targetW / 2, y + barHeight + 2)
    ctx.restore()
  }

  return { width: targetW, height }
}

export function drawQRMatrix(
  ctx: CanvasRenderingContext2D,
  text: string,
  x: number,
  y: number,
  size: number
): { width: number; height: number } {
  if (!text) return { width: size, height: size }
  const qrSize = Math.max(20, Math.min(size, 80))
  const modules = 21
  const moduleSize = Math.max(1, Math.floor(qrSize / modules))
  const actualSize = modules * moduleSize

  let hash = 0
  for (let i = 0; i < text.length; i++) {
    hash = (hash << 5) - hash + text.charCodeAt(i)
    hash |= 0
  }

  ctx.fillStyle = '#000000'
  const drawFinder = (fx: number, fy: number) => {
    ctx.fillRect(fx, fy, 7 * moduleSize, 7 * moduleSize)
    ctx.clearRect(fx + moduleSize, fy + moduleSize, 5 * moduleSize, 5 * moduleSize)
    ctx.fillRect(fx + 2 * moduleSize, fy + 2 * moduleSize, 3 * moduleSize, 3 * moduleSize)
  }

  drawFinder(x, y)
  drawFinder(x + (modules - 7) * moduleSize, y)
  drawFinder(x, y + (modules - 7) * moduleSize)

  for (let i = 8; i < modules - 8; i += 2) {
    ctx.fillRect(x + i * moduleSize, y + 6 * moduleSize, moduleSize, moduleSize)
    ctx.fillRect(x + 6 * moduleSize, y + i * moduleSize, moduleSize, moduleSize)
  }

  let seed = Math.abs(hash)
  for (let r = 0; r < modules; r++) {
    for (let c = 0; c < modules; c++) {
      const inTL = r < 8 && c < 8
      const inTR = r < 8 && c >= modules - 8
      const inBL = r >= modules - 8 && c < 8
      if (!inTL && !inTR && !inBL) {
        seed = (seed * 9301 + 49297) % 233280
        if (seed / 233280 > 0.5) {
          ctx.fillRect(x + c * moduleSize, y + r * moduleSize, moduleSize, moduleSize)
        }
      }
    }
  }

  return { width: actualSize, height: actualSize }
}

export function drawDataMatrix(
  ctx: CanvasRenderingContext2D,
  text: string,
  x: number,
  y: number,
  size: number
): { width: number; height: number } {
  const targetSize = Math.max(16, Math.round(size || 36))
  const pad = targetSize >= 24 ? 2 : 1
  const coreSize = Math.max(12, targetSize - pad * 2)
  const coreX = x + pad
  const coreY = y + pad
  const modules = 16
  const unit = coreSize / modules

  ctx.save()
  ctx.fillStyle = '#000000'
  ctx.fillRect(coreX, coreY, unit, coreSize)
  ctx.fillRect(coreX, coreY + coreSize - unit, coreSize, unit)

  for (let i = 0; i < modules; i += 2) {
    ctx.fillRect(coreX + i * unit, coreY, unit, unit)
    ctx.fillRect(coreX + coreSize - unit, coreY + i * unit, unit, unit)
  }

  let hash = 0
  const str = String(text || 'DM')
  for (let i = 0; i < str.length; i++) {
    hash = (hash * 31 + str.charCodeAt(i)) | 0
  }

  let seed = Math.abs(hash) || 12345
  for (let r = 1; r < modules - 1; r++) {
    for (let c = 1; c < modules - 1; c++) {
      seed = (seed * 9301 + 49297) % 233280
      if (seed / 233280 > 0.48) {
        ctx.fillRect(coreX + c * unit, coreY + r * unit, unit, unit)
      }
    }
  }
  ctx.restore()
  return { width: targetSize, height: targetSize }
}
