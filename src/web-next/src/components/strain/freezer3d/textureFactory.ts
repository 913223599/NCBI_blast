/**
 * 3D 超低温冰箱数字孪生程序化 Canvas 高清纹理工厂
 * - 纯 Canvas 2D 绘制，不依赖外部图片资源；
 * - 无 2D 上下文环境（如 jsdom 离线单测）下安全返回 null。
 */
import * as THREE from 'three'

function createCanvas2D(
  width: number,
  height: number,
): { canvas: HTMLCanvasElement; ctx: CanvasRenderingContext2D } | null {
  if (typeof document === 'undefined') {
    return null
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

function finalizeTexture(
  canvas: HTMLCanvasElement,
  repeat = false,
): THREE.CanvasTexture {
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  texture.anisotropy = 4
  if (repeat) {
    texture.wrapS = THREE.RepeatWrapping
    texture.wrapT = THREE.RepeatWrapping
  }
  texture.needsUpdate = true
  return texture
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

/** 绘制外门顶部嵌入式科技蓝 LCD 控制面板纹理 */
export function createFreezerLcdTexture(
  name: string,
  model: string,
  location: string,
  occupiedCount: number,
  totalCount: number,
): THREE.CanvasTexture | null {
  const res = createCanvas2D(512, 256)
  if (!res) return null
  const { canvas, ctx } = res

  // 深蓝科技背板渐变
  const bgGrad = ctx.createLinearGradient(0, 0, 512, 256)
  bgGrad.addColorStop(0, '#091526')
  bgGrad.addColorStop(1, '#0f2744')
  ctx.fillStyle = bgGrad
  ctx.fillRect(0, 0, 512, 256)

  // 外框霓虹边线
  ctx.strokeStyle = '#38bdf8'
  ctx.lineWidth = 4
  drawRoundedRect(ctx, 8, 8, 496, 240, 14)
  ctx.stroke()

  // 顶栏状态标签
  ctx.fillStyle = 'rgba(16, 185, 129, 0.22)'
  drawRoundedRect(ctx, 24, 22, 124, 28, 14)
  ctx.fill()
  ctx.strokeStyle = '#10b981'
  ctx.lineWidth = 1.5
  ctx.stroke()

  ctx.fillStyle = '#34d399'
  ctx.font = 'bold 14px "Segoe UI", system-ui, sans-serif'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText('ONLINE -80C', 86, 36)

  // 设备名称
  ctx.textAlign = 'left'
  ctx.fillStyle = '#f8fafc'
  ctx.font = 'bold 24px "Segoe UI", "Microsoft YaHei", sans-serif'
  ctx.fillText(truncateText(ctx, name, 320), 164, 36)

  // 型号与位置副标题
  ctx.fillStyle = '#94a3b8'
  ctx.font = '15px "Segoe UI", "Microsoft YaHei", sans-serif'
  ctx.fillText(truncateText(ctx, `${model}  |  ${location}`, 460), 24, 72)

  // 温度主读数区 + 微型温度稳定趋势曲线
  ctx.fillStyle = 'rgba(14, 165, 233, 0.12)'
  drawRoundedRect(ctx, 24, 94, 228, 102, 12)
  ctx.fill()
  ctx.strokeStyle = 'rgba(56, 189, 248, 0.4)'
  ctx.lineWidth = 1.5
  ctx.stroke()

  ctx.fillStyle = '#7dd3fc'
  ctx.font = '13px "Segoe UI", system-ui, sans-serif'
  ctx.fillText('CHAMBER TEMP', 40, 114)

  ctx.fillStyle = '#38bdf8'
  ctx.font = 'bold 42px "Consolas", "Segoe UI", monospace'
  ctx.fillText('-80.0 °C', 38, 152)

  // 微型温度曲线
  const sparkPoints: Array<[number, number]> = [
    [40, 180],
    [66, 178],
    [94, 181],
    [122, 179],
    [150, 178],
    [178, 180],
    [206, 179],
    [234, 179],
  ]
  ctx.strokeStyle = '#34d399'
  ctx.lineWidth = 2
  ctx.beginPath()
  for (let i = 0; i < sparkPoints.length; i++) {
    const pt = sparkPoints[i]!
    if (i === 0) ctx.moveTo(pt[0], pt[1])
    else ctx.lineTo(pt[0], pt[1])
  }
  ctx.stroke()

  // 右侧实时库存进度面板
  const safeTotal = Math.max(0, totalCount)
  const safeOcc = Math.max(0, Math.min(occupiedCount, safeTotal || occupiedCount))
  const pct = safeTotal > 0 ? Math.round((safeOcc / safeTotal) * 100) : 0

  ctx.fillStyle = 'rgba(30, 41, 59, 0.72)'
  drawRoundedRect(ctx, 268, 94, 220, 102, 12)
  ctx.fill()
  ctx.strokeStyle = 'rgba(148, 163, 184, 0.35)'
  ctx.stroke()

  ctx.fillStyle = '#cbd5e1'
  ctx.font = '13px "Segoe UI", "Microsoft YaHei", sans-serif'
  ctx.fillText('SPECIMEN CAPACITY', 284, 114)

  ctx.fillStyle = '#f8fafc'
  ctx.font = 'bold 26px "Consolas", "Segoe UI", monospace'
  ctx.fillText(`${safeOcc} / ${safeTotal}`, 284, 148)

  ctx.textAlign = 'right'
  ctx.fillStyle = pct >= 85 ? '#fbbf24' : '#38bdf8'
  ctx.font = 'bold 20px "Consolas", sans-serif'
  ctx.fillText(`${pct}%`, 472, 148)

  // 进度条轨道与填充
  ctx.textAlign = 'left'
  ctx.fillStyle = '#1e293b'
  drawRoundedRect(ctx, 284, 170, 188, 12, 6)
  ctx.fill()

  const fillW = Math.max(8, Math.round((188 * Math.min(100, pct)) / 100))
  if (pct > 0) {
    const barGrad = ctx.createLinearGradient(284, 0, 284 + fillW, 0)
    barGrad.addColorStop(0, '#0ea5e9')
    barGrad.addColorStop(1, pct >= 85 ? '#f59e0b' : '#22d3ee')
    ctx.fillStyle = barGrad
    drawRoundedRect(ctx, 284, 170, fillW, 12, 6)
    ctx.fill()
  }

  // 底栏提示条
  ctx.fillStyle = '#64748b'
  ctx.font = '12px "Consolas", "Segoe UI", sans-serif'
  ctx.fillText('ULT BIO-BANK DIGITAL TWIN  |  DUAL-COOLING LOCK', 24, 224)

  return finalizeTexture(canvas)
}

/** 绘制不锈钢冻存架前面板拉丝金属标牌纹理 */
export function createRackLabelTexture(
  name: string,
  occupiedCount: number,
  totalCount: number,
): THREE.CanvasTexture | null {
  const res = createCanvas2D(256, 128)
  if (!res) return null
  const { canvas, ctx } = res

  const metalGrad = ctx.createLinearGradient(0, 0, 0, 128)
  metalGrad.addColorStop(0, '#e2e8f0')
  metalGrad.addColorStop(0.5, '#cbd5e1')
  metalGrad.addColorStop(1, '#94a3b8')
  ctx.fillStyle = metalGrad
  ctx.fillRect(0, 0, 256, 128)

  // 水平拉丝纹理线
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.25)'
  ctx.lineWidth = 1
  for (let y = 4; y < 128; y += 6) {
    ctx.beginPath()
    ctx.moveTo(0, y)
    ctx.lineTo(256, y)
    ctx.stroke()
  }

  ctx.strokeStyle = '#475569'
  ctx.lineWidth = 4
  ctx.strokeRect(4, 4, 248, 120)

  ctx.fillStyle = '#0f172a'
  ctx.font = 'bold 28px "Segoe UI", "Microsoft YaHei", sans-serif'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText(truncateText(ctx, name, 220), 128, 46)

  const pct = totalCount > 0 ? Math.round((occupiedCount / totalCount) * 100) : 0
  ctx.fillStyle = '#0369a1'
  ctx.font = 'bold 20px "Consolas", "Segoe UI", monospace'
  ctx.fillText(`${occupiedCount}/${totalCount} (${pct}%)`, 128, 90)

  return finalizeTexture(canvas)
}

/** 绘制冻存盒侧面科研标签纹理 */
export function createBoxLabelTexture(
  name: string,
  rows: number,
  cols: number,
  occupiedCount: number,
): THREE.CanvasTexture | null {
  const res = createCanvas2D(256, 96)
  if (!res) return null
  const { canvas, ctx } = res

  ctx.fillStyle = '#f8fafc'
  ctx.fillRect(0, 0, 256, 96)

  // 左侧冷链蓝色色带
  ctx.fillStyle = '#0284c7'
  ctx.fillRect(0, 0, 18, 96)

  ctx.strokeStyle = '#cbd5e1'
  ctx.lineWidth = 3
  ctx.strokeRect(2, 2, 252, 92)

  ctx.fillStyle = '#0f172a'
  ctx.font = 'bold 21px "Consolas", "Segoe UI", sans-serif'
  ctx.textAlign = 'left'
  ctx.textBaseline = 'middle'
  ctx.fillText(truncateText(ctx, name, 215), 28, 32)

  ctx.fillStyle = '#475569'
  ctx.font = '16px "Consolas", "Segoe UI", sans-serif'
  const total = rows * cols
  ctx.fillText(`${rows}x${cols}  |  ${occupiedCount}/${total} TUBES`, 28, 66)

  return finalizeTexture(canvas)
}

/** 绘制浅冷灰蓝实验室防静电网格地面纹理 */
export function createLabFloorTexture(): THREE.CanvasTexture | null {
  const res = createCanvas2D(512, 512)
  if (!res) return null
  const { canvas, ctx } = res

  ctx.fillStyle = '#edf2f7'
  ctx.fillRect(0, 0, 512, 512)

  // 细网格线
  ctx.strokeStyle = '#e2e8f0'
  ctx.lineWidth = 1
  for (let i = 0; i <= 512; i += 64) {
    ctx.beginPath()
    ctx.moveTo(i, 0)
    ctx.lineTo(i, 512)
    ctx.stroke()

    ctx.beginPath()
    ctx.moveTo(0, i)
    ctx.lineTo(512, i)
    ctx.stroke()
  }

  // 主分格线
  ctx.strokeStyle = '#cbd5e1'
  ctx.lineWidth = 2
  ctx.strokeRect(0, 0, 512, 512)

  const tex = finalizeTexture(canvas, true)
  tex.repeat.set(16, 16)
  return tex
}

/** 绘制绝热内门左上角隔层编号牌纹理（如 L1 / L2） */
export function createInnerDoorBadgeTexture(label: string): THREE.CanvasTexture | null {
  const res = createCanvas2D(128, 64)
  if (!res) return null
  const { canvas, ctx } = res

  ctx.fillStyle = '#0f172a'
  drawRoundedRect(ctx, 2, 2, 124, 60, 10)
  ctx.fill()
  ctx.strokeStyle = '#38bdf8'
  ctx.lineWidth = 3
  ctx.stroke()

  ctx.fillStyle = '#f8fafc'
  ctx.font = 'bold 30px "Consolas", "Segoe UI", sans-serif'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText(truncateText(ctx, label, 104), 64, 33)

  return finalizeTexture(canvas)
}

/** 绘制单层抽屉前挡板拉丝标签与占用率指示条 */
export function createDrawerLabelTexture(
  name: string,
  boxCount: number,
  occupiedCount: number,
  totalCount: number,
): THREE.CanvasTexture | null {
  const res = createCanvas2D(256, 72)
  if (!res) return null
  const { canvas, ctx } = res

  ctx.fillStyle = '#f8fafc'
  ctx.fillRect(0, 0, 256, 72)

  ctx.fillStyle = '#0ea5e9'
  ctx.fillRect(0, 0, 12, 72)

  ctx.strokeStyle = '#94a3b8'
  ctx.lineWidth = 2
  ctx.strokeRect(1, 1, 254, 70)

  ctx.fillStyle = '#0f172a'
  ctx.font = 'bold 21px "Segoe UI", "Microsoft YaHei", sans-serif'
  ctx.textAlign = 'left'
  ctx.textBaseline = 'middle'
  ctx.fillText(truncateText(ctx, name, 148), 20, 24)

  ctx.textAlign = 'right'
  ctx.fillStyle = '#0369a1'
  ctx.font = 'bold 16px "Consolas", sans-serif'
  ctx.fillText(`${boxCount}盒`, 242, 24)

  const pct = totalCount > 0 ? Math.min(100, Math.round((occupiedCount / totalCount) * 100)) : 0
  ctx.textAlign = 'left'
  ctx.fillStyle = '#475569'
  ctx.font = '14px "Consolas", sans-serif'
  ctx.fillText(`${occupiedCount}/${totalCount} (${pct}%)`, 20, 52)

  // 右下角迷你进度条
  ctx.fillStyle = '#e2e8f0'
  drawRoundedRect(ctx, 142, 46, 100, 10, 5)
  ctx.fill()
  if (pct > 0) {
    ctx.fillStyle = pct >= 85 ? '#f59e0b' : '#0284c7'
    drawRoundedRect(ctx, 142, 46, Math.max(8, Math.round(pct)), 10, 5)
    ctx.fill()
  }

  return finalizeTexture(canvas)
}

/** 绘制单层抽屉展开时盒盖俯视简标纹理 */
export function createBoxTopOverviewTexture(
  name: string,
  rows: number,
  cols: number,
  occupiedCount: number,
): THREE.CanvasTexture | null {
  const res = createCanvas2D(256, 160)
  if (!res) return null
  const { canvas, ctx } = res

  ctx.fillStyle = 'rgba(248, 250, 252, 0.94)'
  drawRoundedRect(ctx, 6, 6, 244, 148, 12)
  ctx.fill()

  ctx.strokeStyle = '#0284c7'
  ctx.lineWidth = 4
  ctx.stroke()

  ctx.fillStyle = '#0284c7'
  ctx.fillRect(14, 18, 228, 8)

  ctx.fillStyle = '#0f172a'
  ctx.font = 'bold 28px "Consolas", "Segoe UI", sans-serif'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText(truncateText(ctx, name, 212), 128, 66)

  const total = Math.max(1, rows * cols)
  const pct = Math.min(100, Math.round((occupiedCount / total) * 100))
  ctx.fillStyle = '#334155'
  ctx.font = 'bold 20px "Consolas", sans-serif'
  ctx.fillText(`${occupiedCount} / ${total} (${rows}x${cols})`, 128, 106)

  ctx.fillStyle = '#cbd5e1'
  drawRoundedRect(ctx, 32, 130, 192, 10, 5)
  ctx.fill()
  if (pct > 0) {
    ctx.fillStyle = pct >= 85 ? '#f59e0b' : '#10b981'
    drawRoundedRect(ctx, 32, 130, Math.max(10, Math.round((192 * pct) / 100)), 10, 5)
    ctx.fill()
  }

  return finalizeTexture(canvas)
}

/** 绘制特写冻存盒边缘行列坐标刻尺纹理（A..I 或 1..9） */
export function createBoxCoordRulerTexture(
  labels: string[],
  horizontal: boolean,
): THREE.CanvasTexture | null {
  const count = Math.max(1, labels.length)
  const width = horizontal ? 512 : 64
  const height = horizontal ? 64 : 512
  const res = createCanvas2D(width, height)
  if (!res) return null
  const { canvas, ctx } = res

  ctx.fillStyle = '#e2e8f0'
  ctx.fillRect(0, 0, width, height)
  ctx.strokeStyle = '#94a3b8'
  ctx.lineWidth = 2
  ctx.strokeRect(1, 1, width - 2, height - 2)

  ctx.fillStyle = '#0f172a'
  ctx.font = 'bold 24px "Consolas", "Segoe UI", sans-serif'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'

  for (let i = 0; i < count; i++) {
    const label = labels[i] ?? ''
    if (horizontal) {
      const x = ((i + 0.5) / count) * width
      ctx.fillText(label, x, height / 2)
    } else {
      const y = ((i + 0.5) / count) * height
      ctx.fillText(label, width / 2, y)
    }
  }

  return finalizeTexture(canvas)
}
