/**
 * 3D 超低温冰箱渲染画质与低配设备自适应分级配置模块
 * - 支持自动探测 WebGL 2 / GPU 渲染器 / CPU 核心数并推荐档位；
 * - 支持用户手动切换「自动识别 / 高清画质 / 流畅模式」。
 */

export type Freezer3DRenderMode = 'auto' | 'quality' | 'performance'
export type Freezer3DRenderTier = 'quality' | 'performance'

export interface DetectedGpuInfo {
  isWebGL2: boolean
  maxAnisotropy: number
  rendererName: string
  hardwareConcurrency: number
  isLowEndGpu: boolean
  recommendedTier: Freezer3DRenderTier
}

export interface Freezer3DRenderProfile {
  mode: Freezer3DRenderMode
  tier: Freezer3DRenderTier
  pixelRatioCap: number
  antialias: boolean
  enableShadows: boolean
  enableContactShadowDecal: boolean
  enableEnvironmentMap: boolean
  enableSurfaceMaps: boolean
  useLightweightMaterials: boolean
  textureScale: number
  maxAnisotropy: number
  pulseMaxFps: number
}

const SOFTWARE_RENDERER_RE =
  /swiftshader|llvmpipe|softpipe|microsoft basic render|warp|vmware|virtualbox|parallels/i
const ENTRY_IGPU_RE =
  /intel.*hd graphics|intel.*uhd graphics(?:\s*(?:600|605|610|615|620|630))?\b|radeon\(tm\)\s*r[2345]\b/i

interface WebGLDebugRendererExt {
  UNMASKED_RENDERER_WEBGL: number
}

interface AnisotropicExt {
  MAX_TEXTURE_MAX_ANISOTROPY_EXT: number
}

/** 判定当前显卡/环境是否属于软件渲染或低配入门核显 */
export function isLowEndGpuRenderer(
  rendererName: string,
  isWebGL2: boolean,
  hardwareConcurrency = 0,
): boolean {
  if (!isWebGL2) {
    return true
  }
  const cleanName = String(rendererName || '').trim()
  if (cleanName && (SOFTWARE_RENDERER_RE.test(cleanName) || ENTRY_IGPU_RE.test(cleanName))) {
    return true
  }
  if (hardwareConcurrency > 0 && hardwareConcurrency <= 4) {
    return true
  }
  return false
}

function readRendererString(
  gl: WebGLRenderingContext | WebGL2RenderingContext,
): string {
  try {
    const debugExt = gl.getExtension('WEBGL_debug_renderer_info') as WebGLDebugRendererExt | null
    if (debugExt) {
      const unmasked = gl.getParameter(debugExt.UNMASKED_RENDERER_WEBGL)
      if (typeof unmasked === 'string' && unmasked.trim()) {
        return unmasked.trim()
      }
    }
    const baseRenderer = gl.getParameter(gl.RENDERER)
    return typeof baseRenderer === 'string' ? baseRenderer.trim() : ''
  } catch {
    return ''
  }
}

function readMaxAnisotropy(gl: WebGLRenderingContext | WebGL2RenderingContext): number {
  try {
    const ext = (
      gl.getExtension('EXT_texture_filter_anisotropic') ||
      gl.getExtension('MOZ_EXT_texture_filter_anisotropic') ||
      gl.getExtension('WEBKIT_EXT_texture_filter_anisotropic')
    ) as AnisotropicExt | null
    if (!ext) return 1
    const val = Number(gl.getParameter(ext.MAX_TEXTURE_MAX_ANISOTROPY_EXT))
    return Number.isFinite(val) && val >= 1 ? Math.min(16, Math.trunc(val)) : 1
  } catch {
    return 1
  }
}

function isContextWebGL2(gl: WebGLRenderingContext | WebGL2RenderingContext): boolean {
  if (typeof WebGL2RenderingContext !== 'undefined' && gl instanceof WebGL2RenderingContext) {
    return true
  }
  const maybe2 = gl as { drawBuffers?: unknown; MAX_SAMPLES?: unknown }
  return typeof maybe2.drawBuffers === 'function' && typeof maybe2.MAX_SAMPLES === 'number'
}

/** 探测当前宿主 GPU 与 WebGL 能力；传入已有上下文时避免创建临时画布 */
export function detectGpuHardwareProfile(
  existingGl?: WebGLRenderingContext | WebGL2RenderingContext | null,
): DetectedGpuInfo {
  const hwThreads =
    typeof navigator !== 'undefined' && typeof navigator.hardwareConcurrency === 'number'
      ? navigator.hardwareConcurrency
      : 0

  if (existingGl) {
    const isWebGL2 = isContextWebGL2(existingGl)
    const rendererName = readRendererString(existingGl)
    const maxAnisotropy = readMaxAnisotropy(existingGl)
    const isLowEndGpu = isLowEndGpuRenderer(rendererName, isWebGL2, hwThreads)
    return {
      isWebGL2,
      maxAnisotropy,
      rendererName,
      hardwareConcurrency: hwThreads,
      isLowEndGpu,
      recommendedTier: isLowEndGpu ? 'performance' : 'quality',
    }
  }

  if (typeof document === 'undefined') {
    const isLowEndGpu = isLowEndGpuRenderer('', false, hwThreads)
    return {
      isWebGL2: false,
      maxAnisotropy: 1,
      rendererName: '',
      hardwareConcurrency: hwThreads,
      isLowEndGpu,
      recommendedTier: 'performance',
    }
  }

  let tempGl: WebGLRenderingContext | WebGL2RenderingContext | null = null
  let tempIsWebGL2 = false
  try {
    const canvas = document.createElement('canvas')
    const gl2 = canvas.getContext('webgl2')
    if (gl2) {
      tempGl = gl2
      tempIsWebGL2 = true
    } else {
      const gl1 =
        (canvas.getContext('webgl') as WebGLRenderingContext | null) ||
        (canvas.getContext('experimental-webgl') as WebGLRenderingContext | null)
      tempGl = gl1
      tempIsWebGL2 = false
    }
    if (!tempGl) {
      return {
        isWebGL2: false,
        maxAnisotropy: 1,
        rendererName: '',
        hardwareConcurrency: hwThreads,
        isLowEndGpu: true,
        recommendedTier: 'performance',
      }
    }
    const rendererName = readRendererString(tempGl)
    const maxAnisotropy = readMaxAnisotropy(tempGl)
    const isLowEndGpu = isLowEndGpuRenderer(rendererName, tempIsWebGL2, hwThreads)
    return {
      isWebGL2: tempIsWebGL2,
      maxAnisotropy,
      rendererName,
      hardwareConcurrency: hwThreads,
      isLowEndGpu,
      recommendedTier: isLowEndGpu ? 'performance' : 'quality',
    }
  } catch {
    return {
      isWebGL2: false,
      maxAnisotropy: 1,
      rendererName: '',
      hardwareConcurrency: hwThreads,
      isLowEndGpu: true,
      recommendedTier: 'performance',
    }
  } finally {
    try {
      const loseExt = tempGl?.getExtension('WEBGL_lose_context') as
        | { loseContext: () => void }
        | null
        | undefined
      loseExt?.loseContext()
    } catch {
      // 忽略测试/无上下文环境下的清理异常
    }
  }
}

/** 归一化持久化读取到的 3D 渲染模式值 */
export function normalizeFreezer3DRenderMode(raw: unknown): Freezer3DRenderMode {
  if (raw === 'quality' || raw === 'performance' || raw === 'auto') {
    return raw
  }
  return 'auto'
}

/** 根据用户偏好与硬件探测结果生成 3D 场景最终渲染配置档案 */
export function resolveFreezer3DRenderProfile(
  mode: Freezer3DRenderMode,
  detected: DetectedGpuInfo,
): Freezer3DRenderProfile {
  const safeMode = normalizeFreezer3DRenderMode(mode)
  const tier: Freezer3DRenderTier =
    safeMode === 'auto' ? detected.recommendedTier : safeMode
  const safeMaxAniso = Math.max(1, detected.maxAnisotropy || 1)

  if (tier === 'performance') {
    return {
      mode: safeMode,
      tier: 'performance',
      pixelRatioCap: 1,
      antialias: false,
      enableShadows: false,
      enableContactShadowDecal: true,
      enableEnvironmentMap: false,
      enableSurfaceMaps: false,
      useLightweightMaterials: true,
      textureScale: 0.5,
      maxAnisotropy: Math.min(2, safeMaxAniso),
      pulseMaxFps: 24,
    }
  }

  return {
    mode: safeMode,
    tier: 'quality',
    pixelRatioCap: 2,
    antialias: true,
    enableShadows: detected.isWebGL2,
    enableContactShadowDecal: !detected.isWebGL2,
    enableEnvironmentMap: detected.isWebGL2,
    enableSurfaceMaps: true,
    useLightweightMaterials: false,
    textureScale: 1,
    maxAnisotropy: Math.min(8, safeMaxAniso),
    pulseMaxFps: 60,
  }
}
