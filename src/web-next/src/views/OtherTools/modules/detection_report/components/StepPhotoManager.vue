<script setup lang="ts">
import { computed, ref } from 'vue'
import CopyAboveButton from '../../../../../components/common/CopyAboveButton.vue'
import { BioEmptyState } from '../../../../../components/ui'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { photoUrl } from '../detectionReportApi'
import type { DetectionReportSnapshot, PhotoCropRect, ReportPhoto } from '../detectionReportTypes'
import PhotoCropDialog from './PhotoCropDialog.vue'

const props = defineProps<{
  snapshot: DetectionReportSnapshot
  photoKinds: Record<string, string>
  busy: boolean
}>()

const emit = defineEmits<{
  (e: 'upload', file: File, kind: string, caption: string, sampleIds: string[]): void
  (e: 'upload-batch', files: File[], kind: string, caption: string, sampleIds: string[]): void
  (e: 'rotate', photoId: string, angle: 90 | -90 | 180 | 270): void
  (
    e: 'update',
    payload: {
      photo_id: string
      caption?: string
      kind?: string
      included?: boolean
      sample_ids?: string[]
      crop?: PhotoCropRect
      width_cm?: number
      height_cm?: number
    }
  ): void
  (e: 'remove', photoId: string): void
  (e: 'add-no-growth-groups', groupIds: string[], category: string): void
}>()

const { confirm: openConfirmDialog } = useConfirmDialog()
const fileRef = ref<HTMLInputElement | null>(null)
const kind = ref('plate')
const caption = ref('')
const selectedGroupIds = ref<string[]>([])
const editingPhotoId = ref<string | null>(null)
const noGrowthInput = ref('')

const totalBytes = computed(() =>
  (props.snapshot.project?.photos || []).reduce((acc, p) => acc + (p.size_bytes || 0), 0)
)
const totalMb = computed(() => (totalBytes.value / (1024 * 1024)).toFixed(2))
const groupList = computed(() => Object.values(props.snapshot.project?.groups || {}))
const groupIdSet = computed(() => new Set(Object.keys(props.snapshot.project?.groups || {})))
const editingPhoto = computed<ReportPhoto | null>(() => {
  if (!editingPhotoId.value) return null
  return props.snapshot.project?.photos.find((p) => p.id === editingPhotoId.value) || null
})

const rowGroupMap = computed(() => {
  const map = new Map<string, string>()
  for (const row of props.snapshot.project?.rows || []) {
    map.set(row.id, row.group)
  }
  return map
})

function photoSampleIds(photo: ReportPhoto): string[] {
  if (Array.isArray(photo.group_ids)) {
    const seen = new Set<string>()
    const result: string[] = []
    for (const gid of photo.group_ids) {
      if (groupIdSet.value.has(gid) && !seen.has(gid)) {
        seen.add(gid)
        result.push(gid)
      }
    }
    return result
  }
  const seen = new Set<string>()
  const result: string[] = []
  for (const rid of photo.record_ids || []) {
    const gid = rowGroupMap.value.get(rid)
    if (gid && !seen.has(gid)) {
      seen.add(gid)
      result.push(gid)
    }
  }
  return result
}

function submitAddNoGrowthGroups(): void {
  const ids = Array.from(
    new Set(
      noGrowthInput.value
        .split(/[,，、;\s]+/)
        .map((s) => s.trim())
        .filter(Boolean)
    )
  )
  if (ids.length === 0) return
  emit('add-no-growth-groups', ids, '')
  noGrowthInput.value = ''
}

function onNoGrowthKeydown(ev: KeyboardEvent): void {
  if (ev.isComposing) return
  if (ev.key === 'Enter') {
    ev.preventDefault()
    submitAddNoGrowthGroups()
  }
}

function togglePhotoSample(photo: ReportPhoto, gid: string): void {
  const current = photoSampleIds(photo)
  const next = current.includes(gid) ? current.filter((id) => id !== gid) : [...current, gid]
  emit('update', { photo_id: photo.id, sample_ids: next })
}

function clearPhotoSamples(photo: ReportPhoto): void {
  emit('update', { photo_id: photo.id, sample_ids: [] })
}

function copyPrevPhotoSamples(pIdx: number, photo: ReportPhoto): void {
  const prev = props.snapshot.project?.photos[pIdx - 1]
  if (!prev) return
  emit('update', { photo_id: photo.id, sample_ids: photoSampleIds(prev) })
}

function groupTooltip(gid: string, name: string, cultureResult?: string): string {
  const base = name ? `${gid}（${name}）` : gid
  return cultureResult === 'no_growth' ? `${base} · 平板分离培养未见菌落生长` : base
}

function photoSizeCm(photo: ReportPhoto): { w: number; h: number } {
  return {
    w: typeof photo.width_cm === 'number' ? photo.width_cm : 6.0,
    h: typeof photo.height_cm === 'number' ? photo.height_cm : 6.0,
  }
}

function photoRev(photo: ReportPhoto): string {
  const c = photo.crop
  const size = photoSizeCm(photo)
  const sha = (photo.sha256 || '').slice(0, 8)
  return c ? `${sha}-${c.x}-${c.y}-${c.w}-${c.h}-${size.w}-${size.h}` : `${sha}-${size.w}-${size.h}`
}

function previewAspectStyle(photo: ReportPhoto): Record<string, string> {
  const size = photoSizeCm(photo)
  return { aspectRatio: `${size.w} / ${size.h}` }
}

function onFileChange(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const files = Array.from(input.files || [])
  if (files.length > 0) {
    emit('upload-batch', files, kind.value, caption.value, [...selectedGroupIds.value])
  }
  caption.value = ''
  input.value = ''
}

function toggleGroup(gid: string): void {
  const idx = selectedGroupIds.value.indexOf(gid)
  if (idx >= 0) selectedGroupIds.value.splice(idx, 1)
  else selectedGroupIds.value.push(gid)
}

function onSaveCrop(payload: { photo_id: string; crop: PhotoCropRect; width_cm: number; height_cm: number }): void {
  emit('update', payload)
  editingPhotoId.value = null
}

function onRotatePhoto(photoId: string, angle: 90 | -90): void {
  emit('rotate', photoId, angle)
}

async function confirmRemove(photoId: string, filename: string): Promise<void> {
  const ok = await openConfirmDialog({
    title: '删除样本附图',
    message: `确定移除附图「${filename}」？`,
    confirmText: '删除',
    cancelText: '取消',
    danger: true,
  })
  if (ok) emit('remove', photoId)
}
</script>

<template>
  <section v-if="snapshot.project" class="dr-panel" aria-labelledby="dr-photo-heading">
    <div class="dr-section-head">
      <div>
        <h4 id="dr-photo-heading">样本附图管理</h4>
        <p class="dr-section-sub">
          默认居中裁切为 6.0 × 6.0 cm 方形并双栏并排显示，点击「裁切与尺寸」可拖动边框调整。图片独立落盘且不进入 AI 提示词。
        </p>
      </div>
      <span class="dr-chip info">
        {{ snapshot.project.photos.length }} / 60 张 · {{ totalMb }} / 16.00 MB
      </span>
    </div>

    <div class="dr-subpanel">
      <div class="dr-grid-2">
        <div class="dr-field">
          <label for="dr-photo-kind">图片类型</label>
          <select id="dr-photo-kind" v-model="kind" class="dr-input">
            <option v-for="(label, k) in photoKinds" :key="k" :value="k">{{ label }}</option>
          </select>
        </div>
        <div class="dr-field">
          <label for="dr-photo-cap">图注（可选）</label>
          <input id="dr-photo-cap" v-model="caption" type="text" class="dr-input" placeholder="如：48h 平板分离菌落" />
        </div>
      </div>

      <div class="dr-field">
        <label>上传默认关联样本（可留空，批量导入后可在每张图片下方逐一选择）</label>
        <div class="dr-pill-group">
          <button
            v-for="g in groupList"
            :key="g.id"
            type="button"
            class="dr-pill-btn"
            :class="{ active: selectedGroupIds.includes(g.id) }"
            :aria-pressed="selectedGroupIds.includes(g.id)"
            :title="groupTooltip(g.id, g.name, g.culture_result)"
            @click="toggleGroup(g.id)"
          >
            {{ g.id }}
            <span v-if="g.culture_result === 'no_growth'" class="dr-pill-tag">无菌落</span>
          </button>
        </div>
      </div>

      <div class="dr-no-growth-bar">
        <span class="dr-no-growth-label">平板未见菌落生长（无 16S 结果）？</span>
        <input
          v-model="noGrowthInput"
          type="text"
          class="dr-input compact dr-no-growth-input"
          placeholder="输入样本号，如 2202, 2203（可一次填多个）"
          aria-label="补录无菌落样本编号"
          data-testid="photo-add-no-growth-input"
          @keydown="onNoGrowthKeydown"
        />
        <button
          type="button"
          class="dr-btn sm"
          :disabled="busy || !noGrowthInput.trim()"
          data-testid="photo-add-no-growth-btn"
          @click="submitAddNoGrowthGroups"
        >
          添加无菌落样本
        </button>
      </div>
    </div>

    <div
      class="dr-drop-zone"
      role="button"
      tabindex="0"
      @click="fileRef?.click()"
      @keydown.enter.prevent="fileRef?.click()"
      @keydown.space.prevent="fileRef?.click()"
    >
      <svg class="dr-drop-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <rect x="3" y="3" width="18" height="18" rx="2" ry="2" />
        <circle cx="8.5" cy="8.5" r="1.5" />
        <polyline points="21 15 16 10 5 21" />
      </svg>
      <p class="dr-drop-title">点击选择静态图片上传（可多选）</p>
      <p class="dr-drop-desc">支持 JPG / JFIF / PNG / WebP，自动 EXIF 方向校正并压缩至 2000px 内</p>
      <input
        ref="fileRef"
        type="file"
        accept="image/jpeg,image/png,image/webp,.jfif,.jpg,.jpeg,.png,.webp"
        multiple
        hidden
        @change="onFileChange"
      />
    </div>

    <BioEmptyState
      v-if="snapshot.project.photos.length === 0"
      title="暂无附图"
      description="可直接点击下方「下一步」继续 AI 解读与审校。"
      :compact="true"
      icon="inbox"
    />
    <div v-else class="dr-photo-grid">
      <article v-for="(p, pIdx) in snapshot.project.photos" :key="p.id" class="dr-photo-card">
        <div class="dr-photo-thumb" :style="previewAspectStyle(p)">
          <img
            :src="photoUrl(snapshot.project.project_id, p.id, { rev: photoRev(p) })"
            :alt="p.caption || p.filename"
          />
        </div>
        <div class="dr-photo-body">
          <strong class="dr-photo-filename" :title="p.filename">{{ p.filename }}</strong>
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap">
            <select
              class="dr-input compact"
              style="width: auto; min-width: 108px; flex: 1"
              :value="p.kind"
              aria-label="图片类型"
              @change="emit('update', { photo_id: p.id, kind: ($event.target as HTMLSelectElement).value })"
            >
              <option v-for="(label, k) in photoKinds" :key="k" :value="k">{{ label }}</option>
            </select>
            <span style="font-size: 11px; color: #64748b; white-space: nowrap">{{ p.width }} × {{ p.height }}</span>
          </div>
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap">
            <span class="dr-chip info" data-testid="photo-size-badge">
              {{ photoSizeCm(p).w.toFixed(1) }} × {{ photoSizeCm(p).h.toFixed(1) }} cm · {{ photoSizeCm(p).w <= 7.8 ? '双栏' : '单栏' }}
            </span>
          </div>
          <div class="dr-photo-sample-box" data-testid="photo-sample-selector">
            <div class="dr-photo-sample-head">
              <span>关联样本</span>
              <CopyAboveButton
                v-if="pIdx > 0"
                title="沿用上一张附图的关联样本"
                data-testid="photo-sample-copy-above-btn"
                @click="copyPrevPhotoSamples(pIdx, p)"
              />
            </div>
            <div class="dr-photo-sample-pills">
              <button
                type="button"
                class="dr-pill-btn xs"
                :class="{ active: photoSampleIds(p).length === 0 }"
                :aria-pressed="photoSampleIds(p).length === 0"
                data-testid="photo-sample-pill-all"
                @click="clearPhotoSamples(p)"
              >
                本批整体
              </button>
              <button
                v-for="g in groupList"
                :key="`${p.id}-${g.id}`"
                type="button"
                class="dr-pill-btn xs"
                :class="{ active: photoSampleIds(p).includes(g.id) }"
                :aria-pressed="photoSampleIds(p).includes(g.id)"
                :title="groupTooltip(g.id, g.name, g.culture_result)"
                :data-testid="`photo-sample-pill-${g.id}`"
                @click="togglePhotoSample(p, g.id)"
              >
                {{ g.id }}
                <span v-if="g.culture_result === 'no_growth'" class="dr-pill-tag">无菌落</span>
              </button>
            </div>
          </div>
          <div class="dr-inline-copy">
            <input
              type="text"
              class="dr-input compact"
              :value="p.caption"
              placeholder="编辑图注"
              @change="emit('update', { photo_id: p.id, caption: ($event.target as HTMLInputElement).value })"
            />
            <CopyAboveButton
              v-if="pIdx > 0"
              title="沿用上一张附图的图注"
              :disabled="!snapshot.project.photos[pIdx - 1]?.caption"
              @click="emit('update', { photo_id: p.id, caption: snapshot.project!.photos[pIdx - 1]!.caption })"
            />
          </div>
          <div class="dr-bar-between">
            <label class="dr-check-inline">
              <input
                type="checkbox"
                :checked="p.included"
                @change="emit('update', { photo_id: p.id, included: ($event.target as HTMLInputElement).checked })"
              />
              纳入报告
            </label>
            <div class="dr-bar-right" style="gap: 4px">
              <button
                type="button"
                class="dr-btn sm"
                :disabled="busy"
                title="逆时针旋转 90°"
                data-testid="rotate-photo-left-btn"
                @click="onRotatePhoto(p.id, -90)"
              >
                左转
              </button>
              <button
                type="button"
                class="dr-btn sm"
                :disabled="busy"
                title="顺时针旋转 90°"
                data-testid="rotate-photo-right-btn"
                @click="onRotatePhoto(p.id, 90)"
              >
                右转
              </button>
            </div>
          </div>
          <div class="dr-bar-right" style="justify-content: flex-end; gap: 6px">
            <button
              type="button"
              class="dr-btn sm"
              :disabled="busy"
              data-testid="open-photo-crop-btn"
              @click="editingPhotoId = p.id"
            >
              裁切与尺寸
            </button>
            <button type="button" class="dr-btn sm danger-outline" :disabled="busy" @click="confirmRemove(p.id, p.filename)">
              删除
            </button>
          </div>
        </div>
      </article>
    </div>

    <PhotoCropDialog
      :project-id="snapshot.project.project_id"
      :photo="editingPhoto"
      :busy="busy"
      @save="onSaveCrop"
      @rotate="onRotatePhoto"
      @close="editingPhotoId = null"
    />
  </section>
</template>
