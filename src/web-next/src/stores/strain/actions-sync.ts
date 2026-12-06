import type { Ref } from 'vue'
import { getBridge, onEvent } from '../../bridge'
import { createLogger } from '../../utils/logger'
import { migrateLegacyFreezerNaming } from './freezerNaming'
import { normalizeSampleType } from './sampleTypeUtils'
import type { Freezer, StrainRecord } from './types'

const _log = createLogger('StrainSync')

interface RawStrainRecordPayload extends Partial<StrainRecord> {
  freezer_id?: string
  shelf_id?: string
  cabinet_id?: string
  drawer_id?: string
  box_id?: string
  sample_type?: StrainRecord['sampleType']
  sequence_type?: StrainRecord['sequenceType']
  collection_date?: string
  sample_code?: string
  code_source?: string
  code_category?: string
  code_genus?: string
  code_species?: string
  code_passage?: number
  code_serial?: number
  added_at?: string
  sequence?: string
}

interface StrainLoadAllPayload {
  status?: string
  success?: boolean
  error?: string
  freezers?: Freezer[]
  records?: RawStrainRecordPayload[]
  total_count?: number
}

interface SyncActionState {
  freezers: Ref<Freezer[]>
  records: Ref<StrainRecord[]>
  isInitialized: Ref<boolean>
  serverTotalCount: Ref<number>
  getIsUpdating: () => boolean
}

interface SyncEventPayload {
  module?: string
}

export function useSyncActions(
  state: SyncActionState,
  recordsActions: { applyFilters: () => void; loadLysisLinkSummary?: () => Promise<unknown> },
  freezerActions?: { refreshFreezerOccupancy?: (shouldSave?: boolean) => void }
) {
  const {
    freezers,
    records,
    isInitialized,
  } = state

  let isLoading = false
  let pendingForceReload = false
  const getCooldown = () => parseInt(sessionStorage.getItem('sync_cooldown') || '0', 10)
  const setCooldown = () => {
    sessionStorage.setItem('sync_cooldown', Date.now().toString())
  }

  async function initFromDatabase(force = false, throttleRetryCount = 0) {
    const now = Date.now()
    const lastSync = getCooldown()
    if (isLoading) {
      if (force) {
        pendingForceReload = true
      }
      return
    }
    if (!force && now - lastSync < 2500) {
      return
    }

    isLoading = true
    setCooldown()
    let shouldRetryThrottled = false

    try {
      const bridge = getBridge()
      await Promise.resolve(
        bridge.db_load_all<StrainLoadAllPayload | string>(
          (result) => {
            if (!result) {
              return
            }

            try {
              const data: StrainLoadAllPayload | null =
                typeof result === 'string' ? (JSON.parse(result) as StrainLoadAllPayload) : result
              if (!data) {
                return
              }

              if (data.status === 'throttled') {
                if (throttleRetryCount < 2) {
                  _log.debug('[Sync] 后端节流中，稍后自动重试刷新')
                  shouldRetryThrottled = true
                } else {
                  _log.warn('[Sync] 后端连续节流，保留当前内存数据')
                }
                return
              }

              if (data.success === false || data.error) {
                _log.error('[Sync] 加载样本数据返回错误，保留现有列表:', data.error || '未知错误')
                return
              }

              if (data.freezers) {
                _log.debug('[Sync] 收到后端冰箱结构更新，准备同步数据...')
                const nextFreezers: Freezer[] = []
                for (const rawFreezer of data.freezers) {
                  const { freezer: normalized, migrated } = migrateLegacyFreezerNaming(rawFreezer)
                  nextFreezers.push(normalized)
                  if (migrated) {
                    try {
                      bridge.db_save_freezer(normalized)
                    } catch (saveErr) {
                      _log.debug('自动迁移旧冰箱编码保存异常:', saveErr)
                    }
                  }
                }
                freezers.value = nextFreezers
              }

              if (data.records) {
                const processed = data.records.map((r) => {
                  const { sequence: _droppedSeq, ...rest } = r
                  return {
                    ...rest,
                    accession: r.accession || '',
                    name: r.name || '',
                    species: r.species || '',
                    strain: r.strain || '',
                    source: r.source || '',
                    host: r.host || '',
                    country: r.country || '',
                    sampleType: normalizeSampleType(r.sampleType || r.sample_type || 'Other'),
                    sequenceType: r.sequenceType || r.sequence_type || 'DNA',
                    collectionDate: r.collectionDate || r.collection_date || '',
                    sampleCode: r.sampleCode || r.sample_code || '',
                    codeSource: r.codeSource || r.code_source || '',
                    codeCategory: r.codeCategory || r.code_category || '',
                    codeGenus: r.codeGenus || r.code_genus || '',
                    codeSpecies: r.codeSpecies || r.code_species || '',
                    codePassage: r.codePassage ?? r.code_passage ?? 0,
                    codeSerial: r.codeSerial ?? r.code_serial ?? 0,
                    addedAt: r.addedAt || r.added_at || '',
                    freezerId: r.freezer_id || r.freezerId || '',
                    shelfId: r.shelf_id || r.shelfId || '',
                    cabinetId: r.cabinet_id || r.cabinetId || '',
                    drawerId: r.drawer_id || r.drawerId || '',
                    boxId: r.box_id || r.boxId || '',
                    position: r.position || '',
                    metadata: r.metadata || {},
                  } as StrainRecord
                })
                records.value = processed
              }

              if (typeof data.total_count === 'number') {
                state.serverTotalCount.value = data.total_count
              }

              recordsActions.applyFilters()
              _log.debug(`[Sync] 数据加载完成: ${records.value.length} 条样本, ${freezers.value.length} 个冰箱`)

              if (freezerActions?.refreshFreezerOccupancy) {
                _log.debug(`[Sync] 正在从 ${records.value.length} 条样本记录中恢复物理占用拓补...`)
                freezerActions.refreshFreezerOccupancy(false)
              }

              isInitialized.value = true
              _log.debug('[Sync] 系统初始化完成')
            } catch (e) {
              _log.error('[Sync] Parse Error', e)
            }
          },
          force
        )
      )
    } catch (err) {
      _log.error('[Sync] initFromDatabase failed', err)
    } finally {
      isLoading = false
      if (shouldRetryThrottled) {
        await new Promise((resolve) => setTimeout(resolve, 350))
        await initFromDatabase(true, throttleRetryCount + 1)
      } else if (pendingForceReload) {
        pendingForceReload = false
        await initFromDatabase(true, 0)
      }
    }
  }

  let cleanupHandler: (() => void) | null = null

  function setupSync() {
    if (cleanupHandler) return

    cleanupHandler = onEvent((type: string, rawData: unknown) => {
      const data = (rawData || {}) as SyncEventPayload

      if (type === 'data_updated' && data.module === 'strains') {
        const isLocalUpdating = state.getIsUpdating()
        _log.debug(`[Sync] 收到同步信号 | 模块: strains | 本地护盾状态: ${isLocalUpdating}`)
        if (!isLocalUpdating) {
          void initFromDatabase(true)
        } else {
          _log.debug('[Sync] 本地正在写入，跳过本次后端信号拦截')
        }
      }

      // 裂解关联变更后同步刷新列表汇总计数（详情/弹窗自行回刷明细）
      if (type === 'data_updated' && data.module === 'biobank_matching') {
        void recordsActions.loadLysisLinkSummary?.()
      }
    })
  }

  return {
    initFromDatabase,
    setupSync,
    cleanup: () => {
      if (cleanupHandler) {
        cleanupHandler()
        cleanupHandler = null
      }
    },
  }
}
