<script setup lang="ts">
import { computed, ref, onMounted } from 'vue'
import { getBridge } from '../../bridge'
import { useAppStore } from '../../stores/app'
import type { AppLocale } from '../../locales'
import {
  detectGpuHardwareProfile,
  resolveFreezer3DRenderProfile,
  type Freezer3DRenderMode,
} from '../strain/freezer3d/renderProfile'

const appStore = useAppStore()
const selectedLocale = ref<AppLocale>('zh_CN')
const detectedGpu = detectGpuHardwareProfile()

const renderModeOptions: Array<{ value: Freezer3DRenderMode; label: string; desc: string }> = [
  {
    value: 'auto',
    label: '自动识别（推荐）',
    desc: '按显卡与 WebGL 能力自动匹配：集显/软件渲染启用流畅模式，独显启用高清画质',
  },
  {
    value: 'quality',
    label: '高清画质',
    desc: '启用 2x 分辨率、MSAA 抗锯齿、实时软阴影与完整金属拉丝/烤漆 PBR 反射质感',
  },
  {
    value: 'performance',
    label: '流畅模式（低配机推荐）',
    desc: '锁定 1x 分辨率与轻量材质，使用静态底座接触阴影贴图及半分辨率标签贴图以大幅降低 GPU 负载',
  },
]

const resolvedPreviewProfile = computed(() =>
  resolveFreezer3DRenderProfile(appStore.freezer3dRenderMode, detectedGpu),
)

const hardwareSummaryText = computed(() => {
  const gpuLabel = detectedGpu.rendererName || (detectedGpu.isWebGL2 ? 'WebGL 2 设备' : 'WebGL 1 / 无 3D 加速')
  const recommendLabel = detectedGpu.recommendedTier === 'performance' ? '流畅模式' : '高清画质'
  return `${gpuLabel} · 当前自动推荐：${recommendLabel}`
})

function saveLanguage() {
  getBridge().save_ui_language(selectedLocale.value)
  appStore.setLocale(selectedLocale.value)
  appStore.showNotification('界面语言已更新', 'success')
}

function selectRenderMode(mode: Freezer3DRenderMode): void {
  if (appStore.freezer3dRenderMode === mode) return
  appStore.setFreezer3DRenderMode(mode)
  const targetLabel =
    mode === 'auto'
      ? `自动识别（当前生效：${resolvedPreviewProfile.value.tier === 'performance' ? '流畅模式' : '高清画质'}）`
      : mode === 'performance'
        ? '流畅模式'
        : '高清画质'
  appStore.showNotification(`3D 冰箱渲染模式已切换为：${targetLabel}`, 'success')
}

onMounted(() => {
  selectedLocale.value = appStore.locale || 'zh_CN'
})
</script>

<template>
  <div class="panel">
    <header class="panel-header">
      <h2>界面显示与语言</h2>
      <p class="desc">配置界面语言与 3D 超低温冰箱数字孪生渲染性能策略。</p>
    </header>

    <div class="p-card">
      <div class="p-form-group">
        <label>显示语言 (Interface Language)</label>
        <select v-model="selectedLocale" class="p-input">
          <option value="zh_CN">简体中文</option>
          <option value="en_US">English</option>
        </select>
        <p class="hint mt-8">更改语言后，大部分界面标签将立即更新，部分底层日志可能需要重启应用生效。</p>
      </div>
      
      <div style="text-align: right; margin-top: 24px;">
        <button type="button" class="p-btn p-btn-primary" @click="saveLanguage">应用语言偏好</button>
      </div>
    </div>

    <div class="p-card render-card">
      <div class="p-form-group">
        <label>3D 冰箱渲染性能</label>
        <div class="render-mode-group" role="radiogroup" aria-label="3D 冰箱渲染性能">
          <button
            v-for="opt in renderModeOptions"
            :key="opt.value"
            type="button"
            class="render-mode-option"
            :class="{ 'is-active': appStore.freezer3dRenderMode === opt.value }"
            :data-testid="`freezer3d-render-mode-${opt.value}`"
            @click="selectRenderMode(opt.value)"
          >
            <div class="render-mode-title-row">
              <span class="render-mode-title">{{ opt.label }}</span>
              <span v-if="appStore.freezer3dRenderMode === opt.value" class="render-mode-badge">
                已启用
              </span>
            </div>
            <p class="render-mode-desc">{{ opt.desc }}</p>
          </button>
        </div>
        <p class="hint mt-8" data-testid="freezer3d-hardware-summary">
          设备检测：{{ hardwareSummaryText }}。切换后返回 3D 冰箱库页面将自动按新配置重建视图。
        </p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.hint { font-size: 0.8rem; color: #94a3b8; }
.mt-8 { margin-top: 8px; }
.render-card { margin-top: 16px; }
.render-mode-group {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
  margin-top: 8px;
}
.render-mode-option {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s, background-color 0.15s;
}
.render-mode-option:hover {
  border-color: #93c5fd;
  background: #eff6ff;
}
.render-mode-option.is-active {
  border-color: #2563eb;
  background: #eff6ff;
}
.render-mode-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  gap: 8px;
}
.render-mode-title {
  font-size: 0.88rem;
  font-weight: 600;
  color: #0f172a;
}
.render-mode-badge {
  font-size: 0.72rem;
  font-weight: 600;
  color: #1d4ed8;
  background: #dbeafe;
  padding: 2px 8px;
  border-radius: 999px;
}
.render-mode-desc {
  margin: 0;
  font-size: 0.78rem;
  line-height: 1.45;
  color: #64748b;
}
</style>
