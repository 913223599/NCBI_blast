/**
 * 3D 超低温冰箱数字孪生程序化 Canvas 高清纹理工厂
 * - 纯 Canvas 2D 高分绘制（2x 分辨率 + 纵横比匹配 + 高对比度），不依赖外部图片资源；
 * - 无 document 环境（如 vitest Node 环境）安全返回含完整采样参数的安全纹理对象；
 * - 有 document 但无 2D 上下文环境（如无 canvas 扩展的 jsdom）下安全返回 null。
 */
import * as THREE from 'three'

const FONT_UI = '"Segoe UI", "Microsoft YaHei", "PingFang SC", system-ui, sans-serif'
const FONT_MONO = '"Consolas", "Segoe UI", "Microsoft YaHei", monospace'

let runtimeIsWebGL2 = true
let runtimeMaxAnisotropy = 16
let runtimeTextureScale = 1

/** 判断纹理边长是否为 2 的幂（WebGL 1 仅对 POT 贴图原生支持 Mipmap 与 RepeatWrapping） */
export function isPowerOfTwo(value: number): boolean {
  const n = Math.trunc(value)
  return n > 0 && (n & (n - 1)) === 0
}

/** 根据当前渲染器真实 WebGL 能力及画质档位配置纹理采样策略 */
export function configureTextureRuntimeCapabilities(options: {
  isWebGL2: boolean
  maxAnisotropy?: number
  textureScale?: number
}): void {
  runtimeIsWebGL2 = Boolean(options.isWebGL2)
  const cap = Number(options.maxAnisotropy)
  runtimeMaxAnisotropy = Number.isFinite(cap) && cap >= 1 ? Math.min(16, Math.trunc(cap)) : 1
  const scale = Number(options.textureScale)
  runtimeTextureScale = Number.isFinite(scale) ? Math.max(0.5, Math.min(1, scale)) : 1
}

/** 恢复纹理采样能力到默认状态（仅供单元测试隔离调用） */
export function resetTextureRuntimeCapabilities(): void {
  runtimeIsWebGL2 = true
  runtimeMaxAnisotropy = 16
  runtimeTextureScale = 1
}

function shouldDisableMipmapsForSize(width: number, height: number): boolean {
  if (runtimeIsWebGL2) {
    return false
  }
  return width > 0 && height > 0 && (!isPowerOfTwo(width) || !isPowerOfTwo(height))
}

interface CanvasSurface {
  canvas: HTMLCanvasElement
  ctx: CanvasRenderingContext2D | null
}

function createCanvas2D(width: number, height: number): CanvasSurface | null {
  if (typeof document === 'undefined') {
    const fallbackCanvas = { width, height } as unknown as HTMLCanvasElement
    return { canvas: fallbackCanvas, ctx: null }
  }
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const ctx = canvas.getContext('2d')
  if (!ctx) {
    return null
  }
  return { canvas, ctx }
}

/** 按当前渲染档位缩放比例创建动态 UI/标签 Canvas，并自动设置等比坐标系变换 */
function createScaledCanvas2D(logicalWidth: number, logicalHeight: number): CanvasSurface | null {
  if (runtimeTextureScale >= 0.99) {
    return createCanvas2D(logicalWidth, logicalHeight)
  }
  const scaledW = Math.max(4, Math.round((logicalWidth * runtimeTextureScale) / 2) * 2)
  const scaledH = Math.max(4, Math.round((logicalHeight * runtimeTextureScale) / 2) * 2)
  const surface = createCanvas2D(scaledW, scaledH)
  if (!surface) return null
  if (surface.ctx && typeof surface.ctx.scale === 'function') {
    surface.ctx.scale(scaledW / logicalWidth, scaledH / logicalHeight)
  }
  return surface
}

function createDeterministicRng(initialSeed: number): () => number {
  let seed = initialSeed >>> 0
  return (): number => {
    seed = (seed * 1664525 + 1013904223) >>> 0
    return seed / 0x100000000
  }
}

function applyTextureSampling(
  texture: THREE.CanvasTexture,
  repeat: boolean,
  colorSpace: THREE.ColorSpace = THREE.SRGBColorSpace,
): THREE.CanvasTexture {
  const img = texture.image as { width?: number; height?: number } | undefined
  const width = Number(img?.width ?? 0)
  const height = Number(img?.height ?? 0)
  const npotWebgl1 = shouldDisableMipmapsForSize(width, height)

  texture.anisotropy = Math.min(16, runtimeMaxAnisotropy)
  if (npotWebgl1) {
    texture.generateMipmaps = false
    texture.minFilter = THREE.LinearFilter
    texture.wrapS = THREE.ClampToEdgeWrapping
    texture.wrapT = THREE.ClampToEdgeWrapping
  } else {
    texture.generateMipmaps = true
    texture.minFilter = THREE.LinearMipmapLinearFilter
    if (repeat) {
      texture.wrapS = THREE.RepeatWrapping
      texture.wrapT = THREE.RepeatWrapping
    }
  }
  texture.magFilter = THREE.LinearFilter
  texture.colorSpace = colorSpace
  texture.needsUpdate = true
  return texture
}

function finalizeTexture(
  canvas: HTMLCanvasElement,
  repeat = false,
  colorSpace: THREE.ColorSpace = THREE.SRGBColorSpace,
): THREE.CanvasTexture {
  const npotWebgl1 = shouldDisableMipmapsForSize(canvas.width, canvas.height)
  const safeAnisotropy = Math.min(16, runtimeMaxAnisotropy)
  if (typeof document === 'undefined') {
    try {
      const texture = new THREE.CanvasTexture(canvas)
      return applyTextureSampling(texture, repeat, colorSpace)
    } catch {
      const placeholder = {
        image: canvas,
        anisotropy: safeAnisotropy,
        generateMipmaps: !npotWebgl1,
        minFilter: npotWebgl1 ? THREE.LinearFilter : THREE.LinearMipmapLinearFilter,
        magFilter: THREE.LinearFilter,
        colorSpace,
        wrapS: repeat && !npotWebgl1 ? THREE.RepeatWrapping : THREE.ClampToEdgeWrapping,
        wrapT: repeat && !npotWebgl1 ? THREE.RepeatWrapping : THREE.ClampToEdgeWrapping,
        repeat: new THREE.Vector2(1, 1),
        needsUpdate: true,
        dispose: (): void => undefined,
      }
      return placeholder as unknown as THREE.CanvasTexture
    }
  }
  const texture = new THREE.CanvasTexture(canvas)
  return applyTextureSampling(texture, repeat, colorSpace)
}

function drawRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
): void {
  const radius = Math.min(r, w / 2, h / 2)
  ctx.beginPath()
  ctx.moveTo(x + radius, y)
  ctx.lineTo(x + w - radius, y)
  ctx.quadraticCurveTo(x + w, y, x + w, y + radius)
  ctx.lineTo(x + w, y + h - radius)
  ctx.quadraticCurveTo(x + w, y + h, x + w - radius, y + h)
  ctx.lineTo(x + radius, y + h)
  ctx.quadraticCurveTo(x, y + h, x, y + h - radius)
  ctx.lineTo(x, y + radius)
  ctx.quadraticCurveTo(x, y, x + radius, y)
  ctx.closePath()
}

function truncateText(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
): string {
  const clean = text.trim() || '-'
  if (ctx.measureText(clean).width <= maxWidth) {
    return clean
  }
  let end = clean.length
  while (end > 1 && ctx.measureText(`${clean.slice(0, end)}...`).width > maxWidth) {
    end -= 1
  }
  return `${clean.slice(0, end)}...`
}

function fitTextWithFont(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
  baseSize: number,
  minSize: number,
  fontFamily = FONT_UI,
  fontWeight = 'bold',
): string {
  const clean = text.trim() || '-'
  let size = baseSize
  while (size > minSize) {
    ctx.font = `${fontWeight} ${size}px ${fontFamily}`
    if (ctx.measureText(clean).width <= maxWidth) {
      return clean
    }
    size -= 2
  }
  ctx.font = `${fontWeight} ${minSize}px ${fontFamily}`
  return truncateText(ctx, clean, maxWidth)
}

function computeOccupancy(
  occupiedCount: number,
  totalCount: number,
): { safeOcc: number; safeTotal: number; pct: number; isHighLoad: boolean } {
  const safeTotal = Math.max(0, totalCount)
  const safeOcc = Math.max(0, safeTotal > 0 ? Math.min(occupiedCount, safeTotal) : occupiedCount)
  const pct = safeTotal > 0 ? Math.min(100, Math.round((safeOcc / safeTotal) * 100)) : 0
  return {
    safeOcc,
    safeTotal,
    pct,
    isHighLoad: pct >= 85,
  }
}

function drawProgressBar(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  width: number,
  height: number,
  radius: number,
  pct: number,
  trackColor: string,
  fillStart: string,
  fillEnd: string,
): void {
  ctx.fillStyle = trackColor
  drawRoundedRect(ctx, x, y, width, height, radius)
  ctx.fill()

  if (pct <= 0) {
    return
  }
  const minFill = Math.max(height, 12)
  const fillW = Math.min(width, Math.max(minFill, Math.round((width * Math.min(100, pct)) / 100)))
  const barGrad = ctx.createLinearGradient(x, 0, x + fillW, 0)
  barGrad.addColorStop(0, fillStart)
  barGrad.addColorStop(1, fillEnd)
  ctx.fillStyle = barGrad
  drawRoundedRect(ctx, x, y, fillW, height, radius)
  ctx.fill()
}

export interface FreezerLcdCapacityStats {
  sampleCount?: number
  usedBoxes?: number
  totalBoxes?: number
}

/** 绘制外门顶部嵌入式超低温 OLED 控制面板纹理（1024x512，2:1） */
export function createFreezerLcdTexture(
  name: string,
  model: string,
  location: string,
  occupiedCount: number,
  totalCount: number,
  stats?: FreezerLcdCapacityStats,
): THREE.CanvasTexture | null {
  const width = 1024
  const height = 512
  const surface = createScaledCanvas2D(width, height)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    const { safeOcc, safeTotal, pct, isHighLoad } = computeOccupancy(occupiedCount, totalCount)

    // 深邃 OLED 拟真面板背板
    const bgGrad = ctx.createLinearGradient(0, 0, width, height)
    bgGrad.addColorStop(0, '#040914')
    bgGrad.addColorStop(0.55, '#091528')
    bgGrad.addColorStop(1, '#0d1f3a')
    ctx.fillStyle = bgGrad
    ctx.fillRect(0, 0, width, height)

    // 外层金属框与内层高亮青蓝边框
    ctx.strokeStyle = '#1e293b'
    ctx.lineWidth = 8
    drawRoundedRect(ctx, 4, 4, width - 8, height - 8, 28)
    ctx.stroke()

    ctx.strokeStyle = '#38bdf8'
    ctx.lineWidth = 4
    drawRoundedRect(ctx, 16, 16, width - 32, height - 32, 22)
    ctx.stroke()

    // 左上区：状态标签 + 超大号设备名 + 型号
    ctx.fillStyle = 'rgba(16, 185, 129, 0.2)'
    drawRoundedRect(ctx, 42, 40, 172, 42, 21)
    ctx.fill()
    ctx.strokeStyle = '#10b981'
    ctx.lineWidth = 2.5
    ctx.stroke()

    ctx.fillStyle = '#34d399'
    ctx.beginPath()
    ctx.arc(68, 61, 7, 0, Math.PI * 2)
    ctx.fill()

    ctx.font = `bold 21px ${FONT_MONO}`
    ctx.textAlign = 'left'
    ctx.textBaseline = 'middle'
    ctx.fillText('ONLINE', 86, 62)

    ctx.fillStyle = '#ffffff'
    const fittedName = fitTextWithFont(ctx, name, 370, 44, 28, FONT_UI)
    ctx.fillText(fittedName, 232, 62)

    ctx.fillStyle = '#cbd5e1'
    const modelLabel = fitTextWithFont(ctx, `MODEL: ${model || '-'}`, 550, 24, 18, FONT_UI, '600')
    ctx.fillText(modelLabel, 42, 114)

    // 右上区：高对比 -80.0 °C 运行状态卡
    ctx.fillStyle = 'rgba(14, 165, 233, 0.14)'
    drawRoundedRect(ctx, 612, 36, 370, 174, 18)
    ctx.fill()
    ctx.strokeStyle = '#38bdf8'
    ctx.lineWidth = 3
    ctx.stroke()

    ctx.fillStyle = '#7dd3fc'
    ctx.font = `bold 20px ${FONT_MONO}`
    ctx.fillText('CHAMBER TEMP', 640, 66)

    ctx.fillStyle = '#34d399'
    ctx.textAlign = 'right'
    ctx.font = `bold 18px ${FONT_MONO}`
    ctx.fillText('STABLE', 956, 66)

    ctx.textAlign = 'left'
    ctx.fillStyle = '#e0f2fe'
    ctx.font = `bold 72px ${FONT_MONO}`
    ctx.fillText('-80.0 °C', 636, 128)

    // 稳态温度微折线
    const sparkPoints: Array<[number, number]> = [
      [642, 182],
      [688, 178],
      [734, 184],
      [780, 180],
      [826, 178],
      [872, 182],
      [918, 180],
      [956, 180],
    ]
    ctx.strokeStyle = '#34d399'
    ctx.lineWidth = 3.5
    ctx.beginPath()
    for (let i = 0; i < sparkPoints.length; i++) {
      const pt = sparkPoints[i]!
      if (i === 0) ctx.moveTo(pt[0], pt[1])
      else ctx.lineTo(pt[0], pt[1])
    }
    ctx.stroke()

    // 位置信息横条
    ctx.fillStyle = 'rgba(30, 41, 59, 0.78)'
    drawRoundedRect(ctx, 42, 146, 544, 64, 14)
    ctx.fill()
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.4)'
    ctx.lineWidth = 2
    ctx.stroke()

    ctx.fillStyle = '#94a3b8'
    ctx.font = `bold 20px ${FONT_MONO}`
    ctx.fillText('LOC', 62, 179)

    ctx.fillStyle = '#f1f5f9'
    const fittedLoc = fitTextWithFont(ctx, location || '-', 442, 26, 18, FONT_UI, '600')
    ctx.fillText(fittedLoc, 120, 179)

    // 底部实时样本库存占有率大面板
    ctx.fillStyle = 'rgba(15, 23, 42, 0.9)'
    drawRoundedRect(ctx, 42, 234, 940, 206, 18)
    ctx.fill()
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.45)'
    ctx.lineWidth = 2.5
    ctx.stroke()

    ctx.fillStyle = '#cbd5e1'
    ctx.font = `bold 22px ${FONT_MONO}`
    ctx.fillText('INVENTORY OVERVIEW', 70, 266)

    const hasDetailedStats =
      stats !== undefined &&
      (stats.sampleCount !== undefined || stats.usedBoxes !== undefined || stats.totalBoxes !== undefined)
    const pctExact =
      safeTotal > 0
        ? safeOcc === 0
          ? '0%'
          : (safeOcc / safeTotal) * 100 < 10
            ? `${((safeOcc / safeTotal) * 100).toFixed(1)}%`
            : `${pct}%`
        : '0%'

    if (hasDetailedStats) {
      const sCount = Math.max(0, Math.round(stats?.sampleCount ?? 0))
      const uBoxes = Math.max(0, Math.round(stats?.usedBoxes ?? 0))
      const tBoxes = Math.max(0, Math.round(stats?.totalBoxes ?? 0))
      const headline = `${sCount} 株 · ${uBoxes}/${tBoxes} 盒`
      ctx.fillStyle = '#ffffff'
      const fittedHeadline = fitTextWithFont(ctx, headline, 680, 48, 28, FONT_UI, 'bold')
      ctx.fillText(fittedHeadline, 70, 322)

      ctx.fillStyle = '#94a3b8'
      ctx.font = `600 24px ${FONT_MONO}`
      ctx.fillText(`孔位 ${safeOcc} / ${safeTotal} 孔`, 70, 368)
    } else {
      ctx.fillStyle = '#ffffff'
      ctx.font = `bold 56px ${FONT_MONO}`
      ctx.fillText(`${safeOcc} / ${safeTotal}`, 70, 336)
    }

    ctx.textAlign = 'right'
    ctx.fillStyle = isHighLoad ? '#fbbf24' : '#38bdf8'
    ctx.font = `bold 50px ${FONT_MONO}`
    ctx.fillText(pctExact, 952, 330)

    // 饱满大号占有率进度条
    ctx.textAlign = 'left'
    drawProgressBar(
      ctx,
      70,
      398,
      882,
      24,
      12,
      pct,
      '#1e293b',
      '#0ea5e9',
      isHighLoad ? '#f59e0b' : '#22d3ee',
    )

    // 底栏工业标识
    ctx.fillStyle = '#94a3b8'
    ctx.font = `600 18px ${FONT_MONO}`
    ctx.fillText('ULT BIO-BANK DIGITAL TWIN  |  DUAL-COOLING LOCK', 42, 468)
  }

  return finalizeTexture(canvas)
}

/** 绘制不锈钢冻存架前面板高对比铭牌纹理（512x128，严格 4:1） */
export function createRackLabelTexture(
  name: string,
  occupiedCount: number,
  totalCount: number,
): THREE.CanvasTexture | null {
  const width = 512
  const height = 128
  const surface = createScaledCanvas2D(width, height)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    const { safeOcc, safeTotal, pct, isHighLoad } = computeOccupancy(occupiedCount, totalCount)

    // 深石板蓝底色（极微弱纵向质感梯度）
    const bgGrad = ctx.createLinearGradient(0, 0, 0, height)
    bgGrad.addColorStop(0, '#0f172a')
    bgGrad.addColorStop(1, '#162238')
    ctx.fillStyle = bgGrad
    ctx.fillRect(0, 0, width, height)

    // 左侧状态色条（有样本用醒目翠绿，高负载琥珀，空置灰蓝）
    const statusColor = isHighLoad ? '#f59e0b' : safeOcc > 0 ? '#10b981' : '#475569'
    ctx.fillStyle = statusColor
    ctx.fillRect(0, 0, 14, height)

    // 细高亮边框
    ctx.strokeStyle = isHighLoad ? '#fbbf24' : safeOcc > 0 ? '#10b981' : '#475569'
    ctx.lineWidth = 3
    ctx.strokeRect(2, 2, width - 4, height - 4)

    // 右侧高对比统计角标区
    ctx.fillStyle = '#1e293b'
    drawRoundedRect(ctx, 354, 16, 142, 96, 12)
    ctx.fill()
    ctx.strokeStyle = 'rgba(56, 189, 248, 0.55)'
    ctx.lineWidth = 2
    ctx.stroke()

    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.fillStyle = '#ffffff'
    const fittedCount = fitTextWithFont(ctx, `${safeOcc}/${safeTotal}`, 124, 30, 18, FONT_MONO)
    ctx.fillText(fittedCount, 425, 48)

    ctx.fillStyle = isHighLoad ? '#fbbf24' : '#38bdf8'
    ctx.font = `bold 22px ${FONT_MONO}`
    ctx.fillText(`${pct}%`, 425, 88)

    // 左侧纯白超大号加粗单行主标题（自适应缩放）
    ctx.textAlign = 'left'
    ctx.textBaseline = 'middle'
    ctx.fillStyle = '#ffffff'
    const fittedName = fitTextWithFont(ctx, name, 314, 48, 28, FONT_UI)
    ctx.fillText(fittedName, 28, 65)
  }

  return finalizeTexture(canvas)
}

/** 绘制冻存盒侧面科研高对比标签纹理（1024x384，2.67:1 超采样清晰渲染） */
export function createBoxLabelTexture(
  name: string,
  rows: number,
  cols: number,
  occupiedCount: number,
): THREE.CanvasTexture | null {
  const width = 1024
  const height = 384
  const surface = createScaledCanvas2D(width, height)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    const safeRows = Math.max(1, rows)
    const safeCols = Math.max(1, cols)
    const total = safeRows * safeCols
    const { safeOcc, isHighLoad } = computeOccupancy(occupiedCount, total)

    // 纯白纸底（高对比底面保证斜视远观文字锐利可读）
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, width, height)

    // 最左侧窄状态色带（宽度仅 28px，绝不遮挡文字）
    ctx.fillStyle = isHighLoad ? '#f59e0b' : '#0284c7'
    ctx.fillRect(0, 0, 28, height)

    // 加粗深石板蓝外边框
    ctx.strokeStyle = '#1e293b'
    ctx.lineWidth = 8
    ctx.strokeRect(4, 4, width - 8, height - 8)

    // 左侧大号粗体深黑盒号（自适应缩放防止长名截断）
    ctx.fillStyle = '#0f172a'
    ctx.textAlign = 'left'
    ctx.textBaseline = 'middle'
    const fittedName = fitTextWithFont(ctx, name, 570, 128, 60, FONT_UI, 'bold')
    ctx.fillText(fittedName, 54, height / 2)

    // 右侧高对比孔位占用胶囊（深海蓝 / 琥珀底色 + 大号纯白数字）
    const pillX = 656
    const pillY = 58
    const pillW = 328
    const pillH = 268
    ctx.fillStyle = isHighLoad ? '#b45309' : '#0f2942'
    drawRoundedRect(ctx, pillX, pillY, pillW, pillH, 28)
    ctx.fill()
    ctx.strokeStyle = isHighLoad ? '#fbbf24' : '#0284c7'
    ctx.lineWidth = 5
    ctx.stroke()

    ctx.fillStyle = '#ffffff'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    const fittedCount = fitTextWithFont(ctx, `${safeOcc}/${total}`, pillW - 36, 96, 48, FONT_MONO, 'bold')
    ctx.fillText(fittedCount, pillX + pillW / 2, pillY + pillH / 2)
  }

  return finalizeTexture(canvas)
}

/** 绘制高对比医疗洁净室环氧磨石地坪纹理（1024x1024，无缝平铺） */
export function createLabFloorTexture(): THREE.CanvasTexture | null {
  const size = 1024
  const surface = createCanvas2D(size, size)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    // 基础洁净室环氧底色
    ctx.fillStyle = '#e8eff6'
    ctx.fillRect(0, 0, size, size)

    // 对称周期性柔和反射光带（四边边界处亮度严格相等，保证无缝平铺无突变）
    const tileSpan = 256
    for (let tx = 0; tx < size; tx += tileSpan) {
      for (let ty = 0; ty < size; ty += tileSpan) {
        const cx = tx + tileSpan / 2
        const cy = ty + tileSpan / 2
        const radGrad = ctx.createRadialGradient(cx, cy, 12, cx, cy, tileSpan * 0.72)
        radGrad.addColorStop(0, 'rgba(255, 255, 255, 0.42)')
        radGrad.addColorStop(0.65, 'rgba(241, 245, 249, 0.16)')
        radGrad.addColorStop(1, 'rgba(203, 213, 225, 0.12)')
        ctx.fillStyle = radGrad
        ctx.fillRect(tx, ty, tileSpan, tileSpan)
      }
    }

    // 确定性伪随机磨石微颗粒质感（周期环绕，无接缝断点）
    const nextRand = createDeterministicRng(0x5f3759df)
    const speckleColors = [
      'rgba(148, 163, 184, 0.28)',
      'rgba(100, 116, 139, 0.22)',
      'rgba(255, 255, 255, 0.55)',
      'rgba(186, 230, 253, 0.26)',
    ]
    for (let i = 0; i < 1600; i++) {
      const px = Math.floor(nextRand() * (size - 8)) + 4
      const py = Math.floor(nextRand() * (size - 8)) + 4
      const radius = 1 + nextRand() * 2.2
      ctx.fillStyle = speckleColors[i % speckleColors.length]!
      ctx.beginPath()
      ctx.arc(px, py, radius, 0, Math.PI * 2)
      ctx.fill()
    }

    // 精细淡灰青次级辅助网格线
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.34)'
    ctx.lineWidth = 2
    for (let i = tileSpan / 2; i < size; i += tileSpan) {
      ctx.beginPath()
      ctx.moveTo(i, 0)
      ctx.lineTo(i, size)
      ctx.stroke()

      ctx.beginPath()
      ctx.moveTo(0, i)
      ctx.lineTo(size, i)
      ctx.stroke()
    }

    // 清晰淡灰青伸缩缝线条 + 高光凹槽边界
    for (let i = 0; i <= size; i += tileSpan) {
      ctx.strokeStyle = '#94a3b8'
      ctx.lineWidth = 4
      ctx.beginPath()
      ctx.moveTo(i, 0)
      ctx.lineTo(i, size)
      ctx.stroke()

      ctx.beginPath()
      ctx.moveTo(0, i)
      ctx.lineTo(size, i)
      ctx.stroke()

      // 侧边微弱高光营造伸缩缝立体感
      if (i < size) {
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.65)'
        ctx.lineWidth = 1.5
        ctx.beginPath()
        ctx.moveTo(i + 3, 0)
        ctx.lineTo(i + 3, size)
        ctx.stroke()

        ctx.beginPath()
        ctx.moveTo(0, i + 3)
        ctx.lineTo(size, i + 3)
        ctx.stroke()
      }
    }
  }

  const tex = finalizeTexture(canvas, true)
  tex.repeat.set(16, 16)
  return tex
}

/** 绘制绝热内门左上角工业金属面板丝印编号牌纹理（256x128，2:1 适配比例） */
export function createInnerDoorBadgeTexture(label: string): THREE.CanvasTexture | null {
  const width = 256
  const height = 128
  const surface = createScaledCanvas2D(width, height)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    // 工业拉丝金属底板
    const metalGrad = ctx.createLinearGradient(0, 0, 0, height)
    metalGrad.addColorStop(0, '#f1f5f9')
    metalGrad.addColorStop(0.5, '#cbd5e1')
    metalGrad.addColorStop(1, '#94a3b8')
    ctx.fillStyle = metalGrad
    drawRoundedRect(ctx, 4, 4, width - 8, height - 8, 16)
    ctx.fill()

    // 拉丝纹路
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.35)'
    ctx.lineWidth = 1.5
    for (let y = 10; y < height - 10; y += 6) {
      ctx.beginPath()
      ctx.moveTo(10, y)
      ctx.lineTo(width - 10, y)
      ctx.stroke()
    }

    // 深色工业丝印粗描边
    ctx.strokeStyle = '#0f172a'
    ctx.lineWidth = 5
    drawRoundedRect(ctx, 4, 4, width - 8, height - 8, 16)
    ctx.stroke()

    // 顶部丝印提示条
    ctx.fillStyle = '#0f172a'
    ctx.fillRect(14, 12, width - 28, 24)
    ctx.fillStyle = '#38bdf8'
    ctx.font = `bold 14px ${FONT_MONO}`
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.fillText('ULT COMPARTMENT', width / 2, 24)

    // 四角工业铆钉点
    const rivets: Array<[number, number]> = [
      [18, 110],
      [width - 18, 110],
    ]
    ctx.fillStyle = '#475569'
    for (const [rx, ry] of rivets) {
      ctx.beginPath()
      ctx.arc(rx, ry, 4.5, 0, Math.PI * 2)
      ctx.fill()
    }

    // 超大号清晰层号丝印主字
    ctx.fillStyle = '#0f172a'
    const fittedLabel = fitTextWithFont(ctx, label, 200, 56, 32, FONT_MONO)
    ctx.fillText(fittedLabel, width / 2, 74)

    // 底部微提示
    ctx.fillStyle = '#334155'
    ctx.font = `bold 12px ${FONT_MONO}`
    ctx.fillText('INSULATED DOOR', width / 2, 111)
  }

  return finalizeTexture(canvas)
}

/** 绘制单层抽屉前挡板高对比标签与占用率指示条纹理（512x144，3.56:1） */
export function createDrawerLabelTexture(
  name: string,
  boxCount: number,
  occupiedCount: number,
  totalCount: number,
): THREE.CanvasTexture | null {
  const width = 512
  const height = 144
  const surface = createScaledCanvas2D(width, height)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    const { safeOcc, safeTotal, pct, isHighLoad } = computeOccupancy(occupiedCount, totalCount)

    // 浅瓷白底色
    ctx.fillStyle = '#f8fafc'
    ctx.fillRect(0, 0, width, height)

    // 顶部深石板蓝高对比标题栏
    ctx.fillStyle = '#0f172a'
    ctx.fillRect(0, 0, width, 76)

    // 左侧状态色条
    ctx.fillStyle = isHighLoad ? '#f59e0b' : '#0ea5e9'
    ctx.fillRect(0, 0, 16, height)

    // 标题栏底部分隔线
    ctx.fillStyle = '#38bdf8'
    ctx.fillRect(16, 73, width - 16, 3)

    // 清晰外框
    ctx.strokeStyle = '#334155'
    ctx.lineWidth = 4
    ctx.strokeRect(2, 2, width - 4, height - 4)

    // 右上盒数高对比徽章
    ctx.fillStyle = '#1e293b'
    drawRoundedRect(ctx, 386, 14, 110, 48, 10)
    ctx.fill()
    ctx.strokeStyle = '#38bdf8'
    ctx.lineWidth = 2
    ctx.stroke()

    ctx.fillStyle = '#38bdf8'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.font = `bold 24px ${FONT_UI}`
    ctx.fillText(`${Math.max(0, boxCount)}盒`, 441, 38)

    // 标题栏纯白超大号加粗抽屉名称
    ctx.textAlign = 'left'
    ctx.fillStyle = '#ffffff'
    const fittedName = fitTextWithFont(ctx, name, 342, 38, 24, FONT_UI)
    ctx.fillText(fittedName, 30, 39)

    // 下半区：清晰深色样本统计读数 + 右下进度条
    ctx.fillStyle = '#0f172a'
    const fittedStats = fitTextWithFont(ctx, `${safeOcc}/${safeTotal} (${pct}%)`, 234, 28, 18, FONT_MONO)
    ctx.fillText(fittedStats, 30, 110)

    drawProgressBar(
      ctx,
      276,
      98,
      216,
      24,
      12,
      pct,
      '#cbd5e1',
      '#0284c7',
      isHighLoad ? '#f59e0b' : '#0ea5e9',
    )
  }

  return finalizeTexture(canvas)
}

/** 绘制单层抽屉展开时盒盖俯视高对比不透明贴纸纹理（1024x640，1.6:1 超采样） */
export function createBoxTopOverviewTexture(
  name: string,
  rows: number,
  cols: number,
  occupiedCount: number,
): THREE.CanvasTexture | null {
  const width = 1024
  const height = 640
  const surface = createScaledCanvas2D(width, height)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    const safeRows = Math.max(1, rows)
    const safeCols = Math.max(1, cols)
    const total = safeRows * safeCols
    const { safeOcc, pct, isHighLoad } = computeOccupancy(occupiedCount, total)

    // 纯白亮底实体贴纸背景
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, width, height)

    // 顶部厚实深海蓝标题栏（约占 42% 高度）
    const headerH = 268
    ctx.fillStyle = '#0f2942'
    ctx.fillRect(0, 0, width, headerH)
    ctx.fillStyle = isHighLoad ? '#f59e0b' : '#38bdf8'
    ctx.fillRect(0, headerH, width, 12)

    // 加粗深海蓝外边框
    ctx.strokeStyle = '#0f2942'
    ctx.lineWidth = 12
    ctx.strokeRect(6, 6, width - 12, height - 12)

    // 顶栏正中超大号纯白粗体盒号
    ctx.fillStyle = '#ffffff'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    const fittedName = fitTextWithFont(ctx, name, 916, 124, 60, FONT_UI, 'bold')
    ctx.fillText(fittedName, width / 2, headerH / 2)

    // 下半纯白区：左侧超大号高对比孔位统计 + 右侧大号占用率
    ctx.textAlign = 'left'
    ctx.fillStyle = '#0f172a'
    const fittedOcc = fitTextWithFont(ctx, `${safeOcc} / ${total} 孔`, 620, 100, 52, FONT_UI, 'bold')
    ctx.fillText(fittedOcc, 64, 396)

    ctx.textAlign = 'right'
    ctx.fillStyle = isHighLoad ? '#d97706' : '#0369a1'
    ctx.font = `bold 84px ${FONT_MONO}`
    ctx.fillText(`${pct}%`, width - 64, 396)

    // 底部粗壮清晰占用进度条
    ctx.textAlign = 'left'
    drawProgressBar(
      ctx,
      64,
      504,
      width - 128,
      56,
      28,
      pct,
      '#cbd5e1',
      '#0284c7',
      isHighLoad ? '#f59e0b' : '#0ea5e9',
    )
  }

  return finalizeTexture(canvas)
}

/** 绘制特写冻存盒边缘行列坐标刻尺纹理（2x 高清：1024x128 或 128x1024） */
export function createBoxCoordRulerTexture(
  labels: string[],
  horizontal: boolean,
): THREE.CanvasTexture | null {
  const count = Math.max(1, labels.length)
  const width = horizontal ? 1024 : 128
  const height = horizontal ? 128 : 1024
  const surface = createScaledCanvas2D(width, height)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    // 哑光冷灰丝印基底（嵌入式标尺底色，避免浮纸感）
    ctx.fillStyle = '#e2e8f0'
    ctx.fillRect(0, 0, width, height)

    const totalSpan = horizontal ? width : height
    const cellSpan = totalSpan / count
    const fontSize = Math.max(18, Math.min(48, Math.floor(cellSpan * 0.56)))

    // 微弱灰阶分栏衬底
    for (let i = 0; i < count; i++) {
      const start = (i / count) * totalSpan
      const span = ((i + 1) / count) * totalSpan - start
      ctx.fillStyle = i % 2 === 0 ? 'rgba(248, 250, 252, 0.52)' : 'rgba(203, 213, 225, 0.42)'
      if (horizontal) {
        ctx.fillRect(start, 4, span, height - 8)
      } else {
        ctx.fillRect(4, start, width - 8, span)
      }
    }

    // 加深外缘丝印边框与内缘极细压痕线
    ctx.strokeStyle = '#1e293b'
    ctx.lineWidth = 6
    ctx.strokeRect(3, 3, width - 6, height - 6)

    ctx.strokeStyle = 'rgba(255, 255, 255, 0.32)'
    ctx.lineWidth = 1.5
    ctx.strokeRect(7, 7, width - 14, height - 14)

    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'

    for (let i = 0; i < count; i++) {
      // 刻度分割线
      if (i > 0) {
        const pos = (i / count) * totalSpan
        ctx.strokeStyle = '#64748b'
        ctx.lineWidth = 2
        ctx.beginPath()
        if (horizontal) {
          ctx.moveTo(pos, 6)
          ctx.lineTo(pos, height - 6)
        } else {
          ctx.moveTo(6, pos)
          ctx.lineTo(width - 6, pos)
        }
        ctx.stroke()

        // 短粗主刻度线（增强标尺对齐辨识度）
        ctx.strokeStyle = '#0f172a'
        ctx.lineWidth = 3.5
        ctx.beginPath()
        if (horizontal) {
          ctx.moveTo(pos, height - 20)
          ctx.lineTo(pos, height - 4)
        } else {
          ctx.moveTo(width - 20, pos)
          ctx.lineTo(width - 4, pos)
        }
        ctx.stroke()
      }

      const label = labels[i] ?? ''
      ctx.fillStyle = '#0f172a'
      ctx.font = `bold ${fontSize}px ${FONT_MONO}`
      if (horizontal) {
        const x = ((i + 0.5) / count) * width
        ctx.fillText(label, x, height / 2 - 2)
      } else {
        const y = ((i + 0.5) / count) * height
        ctx.fillText(label, width / 2 - 2, y)
      }
    }
  }

  return finalizeTexture(canvas)
}

/** 绘制不锈钢水平拉丝粗糙度线性数据贴图（256x256，无缝平铺） */
export function createBrushedMetalRoughnessMap(): THREE.CanvasTexture | null {
  const size = 256
  const surface = createCanvas2D(size, size)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    // 基准中灰 #808080
    ctx.fillStyle = '#808080'
    ctx.fillRect(0, 0, size, size)

    const nextRand = createDeterministicRng(0x3a7f19c5)

    // 周期性水平拉丝明暗条纹（上下边界周期对齐，左右通贯无接缝）
    for (let y = 0; y < size; y++) {
      const wave =
        Math.sin((y / size) * Math.PI * 2 * 16) * 0.45 +
        Math.sin((y / size) * Math.PI * 2 * 43 + 1.1) * 0.35 +
        (nextRand() - 0.5) * 0.7
      const alpha = Math.min(0.18, Math.abs(wave) * 0.1)
      ctx.fillStyle = wave >= 0 ? `rgba(255, 255, 255, ${alpha})` : `rgba(0, 0, 0, ${alpha})`
      ctx.fillRect(0, y, size, 1)
    }

    // 水平拉丝微细长划痕（跨边界环绕补画确保左右无缝）
    for (let i = 0; i < 420; i++) {
      const x = Math.floor(nextRand() * size)
      const y = Math.floor(nextRand() * size)
      const segLen = 20 + Math.floor(nextRand() * 52)
      const isLight = nextRand() > 0.5
      const alpha = 0.05 + nextRand() * 0.09
      ctx.fillStyle = isLight ? `rgba(220, 220, 220, ${alpha})` : `rgba(40, 40, 40, ${alpha})`
      ctx.fillRect(x, y, segLen, 1)
      if (x + segLen > size) {
        ctx.fillRect(x - size, y, segLen, 1)
      }
    }

    // 确定性伪随机微噪点（低对比灰度微粒）
    for (let i = 0; i < 2200; i++) {
      const px = Math.floor(nextRand() * size)
      const py = Math.floor(nextRand() * size)
      const isLight = nextRand() > 0.5
      ctx.fillStyle = isLight ? 'rgba(176, 176, 176, 0.2)' : 'rgba(84, 84, 84, 0.2)'
      ctx.fillRect(px, py, 1, 1)
    }
  }

  const tex = finalizeTexture(canvas, true, THREE.NoColorSpace)
  tex.repeat.set(2, 2)
  return tex
}

/** 绘制细颗粒粉末烤漆凹凸线性数据贴图（256x256，无缝平铺） */
export function createPowderCoatBumpMap(): THREE.CanvasTexture | null {
  const size = 256
  const surface = createCanvas2D(size, size)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    // 基准中灰 #808080
    ctx.fillStyle = '#808080'
    ctx.fillRect(0, 0, size, size)

    const nextRand = createDeterministicRng(0x6d2b79f5)

    // 确定性柔和微颗粒圆点（低对比不斑驳，边缘 3x3 环绕补画确保无接缝）
    for (let i = 0; i < 1800; i++) {
      const px = nextRand() * size
      const py = nextRand() * size
      const radius = 0.9 + nextRand() * 1.2
      const isRaised = i % 2 === 0
      const alpha = 0.16 + nextRand() * 0.14
      ctx.fillStyle = isRaised
        ? `rgba(152, 152, 152, ${alpha})`
        : `rgba(104, 104, 104, ${alpha})`

      for (let ox = -1; ox <= 1; ox++) {
        const cx = px + ox * size
        if (cx < -radius || cx > size + radius) continue
        for (let oy = -1; oy <= 1; oy++) {
          const cy = py + oy * size
          if (cy < -radius || cy > size + radius) continue
          ctx.beginPath()
          ctx.arc(cx, cy, radius, 0, Math.PI * 2)
          ctx.fill()
        }
      }
    }
  }

  const tex = finalizeTexture(canvas, true, THREE.NoColorSpace)
  tex.repeat.set(6, 6)
  return tex
}

/** 绘制抽屉空盒位透明引导槽位标签纹理（256x160，严格 1.6:1） */
export function createEmptyBaySlotTexture(boxName: string): THREE.CanvasTexture | null {
  const width = 256
  const height = 160
  const surface = createScaledCanvas2D(width, height)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    ctx.clearRect(0, 0, width, height)

    // 半透明浅灰蓝低饱和底色
    ctx.fillStyle = 'rgba(226, 232, 240, 0.38)'
    drawRoundedRect(ctx, 4, 4, width - 8, height - 8, 12)
    ctx.fill()

    // 外围淡石板蓝虚线定位内框
    ctx.save()
    ctx.strokeStyle = 'rgba(100, 116, 139, 0.72)'
    ctx.lineWidth = 2.5
    ctx.setLineDash([10, 6])
    drawRoundedRect(ctx, 12, 12, width - 24, height - 24, 8)
    ctx.stroke()
    ctx.restore()

    // 中央低调清晰的盒号（自适应字体缩放防止长名溢出）
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.fillStyle = '#334155'
    const fittedName = fitTextWithFont(ctx, boxName, width - 48, 30, 16, FONT_UI, 'bold')
    ctx.fillText(fittedName, width / 2, height * 0.42)

    // 下方引导提示小字
    ctx.fillStyle = '#64748b'
    ctx.font = `600 15px ${FONT_UI}`
    ctx.fillText('空位 · 点击入库', width / 2, height * 0.72)
  }

  return finalizeTexture(canvas, false)
}

/** 绘制静态底座接触阴影贴图（256x256，流畅模式下替代实时阴影 Pass） */
export function createContactShadowTexture(): THREE.CanvasTexture | null {
  const size = 256
  const surface = createCanvas2D(size, size)
  if (!surface) return null
  const { canvas, ctx } = surface

  if (ctx) {
    ctx.clearRect(0, 0, size, size)
    const cx = size / 2
    const cy = size / 2
    const grad = ctx.createRadialGradient(cx, cy, size * 0.14, cx, cy, size * 0.5)
    grad.addColorStop(0, 'rgba(15, 23, 42, 0.36)')
    grad.addColorStop(0.55, 'rgba(15, 23, 42, 0.18)')
    grad.addColorStop(0.85, 'rgba(15, 23, 42, 0.05)')
    grad.addColorStop(1, 'rgba(15, 23, 42, 0)')
    ctx.fillStyle = grad
    ctx.fillRect(0, 0, size, size)
  }

  return finalizeTexture(canvas, false)
}
