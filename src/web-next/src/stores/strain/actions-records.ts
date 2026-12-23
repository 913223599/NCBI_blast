import { getBridge } from '../../bridge'
import type {
  GetHostAssayMatrixParams,
  ListAnalysisLinksParams,
  ListHostAssaysParams,
  SaveAnalysisLinkPayload,
  SaveHostAssayPayload,
  SaveSampleBatchPayload,
  StrainDeleteResult,
} from '../../bridge/domains/settingsAndStrain'
import type {
  HostAssayMatrixData,
  HostAssayRecord,
  LysisLinkBundle,
  LysisLinkSummary,
  SampleAnalysisLink,
  SampleBatchRecord,
  SaveLysisLinksPayload,
  SaveLysisLinksResult,
  StrainRecord,
  StrainRecordDetail,
} from './types'
import type { StrainState } from './state'
import { extractLogicalBoxName } from './freezerNaming'
import { normalizeSampleType } from './sampleTypeUtils'
import { markRaw } from 'vue'
import { createLogger } from '../../utils/logger'

const logger = createLogger('StrainRecords')

function normalizeBridgeDeleteResult(
  raw: unknown,
  fallbackMessage: string,
): StrainDeleteResult {
  if (raw && typeof raw === 'object' && 'success' in raw) {
    const obj = raw as StrainDeleteResult & { error?: unknown; detail?: unknown }
    if (!obj.success && !obj.message) {
      const fallback =
        (typeof obj.detail === 'string' && obj.detail.trim()) ||
        (typeof obj.error === 'string' && obj.error.trim()) ||
        fallbackMessage
      return { ...obj, message: fallback }
    }
    return obj
  }
  if (typeof raw === 'boolean') {
    return raw ? { success: true } : { success: false, message: fallbackMessage }
  }
  return { success: false, message: fallbackMessage }
}

async function invokeDeleteBridge(
  invoker: (cb: (ok: boolean, result?: StrainDeleteResult) => void) => unknown,
  fallbackMessage: string,
): Promise<StrainDeleteResult> {
  let callbackOk: boolean | undefined
  let callbackResult: StrainDeleteResult | undefined

  const callback = (ok: boolean, result?: StrainDeleteResult) => {
    callbackOk = ok
    if (result && typeof result === 'object') {
      callbackResult = result
    }
  }

  try {
    const maybePromise = invoker(callback)
    if (
      maybePromise !== null &&
      maybePromise !== undefined &&
      typeof (maybePromise as PromiseLike<unknown>).then === 'function'
    ) {
      const awaited = await (maybePromise as PromiseLike<unknown>)
      if (awaited && typeof awaited === 'object' && 'success' in awaited) {
        return normalizeBridgeDeleteResult(awaited, fallbackMessage)
      }
      if (callbackResult) {
        return normalizeBridgeDeleteResult(callbackResult, fallbackMessage)
      }
      if (typeof awaited === 'boolean') {
        return normalizeBridgeDeleteResult(awaited, fallbackMessage)
      }
      if (typeof callbackOk === 'boolean') {
        return normalizeBridgeDeleteResult(callbackOk, fallbackMessage)
      }
      return { success: false, message: fallbackMessage }
    }

    if (!callbackResult && typeof callbackOk !== 'boolean') {
      // 兼容返回 undefined 但在微任务中触发 callback 的测试桩
      await Promise.resolve()
    }
    if (callbackResult) {
      return normalizeBridgeDeleteResult(callbackResult, fallbackMessage)
    }
    if (typeof callbackOk === 'boolean') {
      return normalizeBridgeDeleteResult(callbackOk, fallbackMessage)
    }
    return { success: false, message: fallbackMessage }
  } catch (err) {
    logger.error('调用样本删除桥接异常:', err)
    const errMsg = err instanceof Error ? err.message : String(err)
    return {
      success: false,
      message: errMsg || fallbackMessage,
    }
  }
}

export function useRecordsActions(state: StrainState) {
  const {
    records,
    filteredRecords,
    searchFilters,
    selectedRecords,
    activeRecord,
    serverTotalCount,
    setIsUpdating
  } = state

  // shiftSelectRange 的 Map 缓存：避免每次 shift-click 都重建
  let _cachedRecordById: Map<string, StrainRecord> | null = null
  let _cachedAccessionMap: Map<string, string[]> | null = null
  let _mapsDirty = true

  function invalidateLookupMaps() {
    _mapsDirty = true
  }

  function ensureLookupMaps() {
    if (!_mapsDirty && _cachedRecordById && _cachedAccessionMap) return
    const recordById = new Map<string, StrainRecord>()
    const accessionMap = new Map<string, string[]>()
    for (let i = 0, len = records.value.length; i < len; i++) {
      const record = records.value[i]
      if (!record) continue
      recordById.set(record.id, record)
      const acc = record.accession
      if (acc) {
        const list = accessionMap.get(acc)
        if (list) {
          list.push(record.id)
        } else {
          accessionMap.set(acc, [record.id])
        }
      }
    }
    _cachedRecordById = recordById
    _cachedAccessionMap = accessionMap
    _mapsDirty = false
  }

  /** 应用过滤器 */
  function applyFilters() {
    const {
      keyword, species, sequenceType, country, dateFrom, dateTo,
      minLength, maxLength, integrityOnly
    } = searchFilters.value

    filteredRecords.value = markRaw(records.value.filter((record: StrainRecord) => {
      // 核心业务：数据完整性检查 (关键字段缺失项)
      if (integrityOnly) {
        const isMissing = !(record.sampleCode || record.accession) || !record.species || !record.collectionDate
        if (!isMissing) return false
      }

      // 核心业务：序列长度区间筛选
      if (minLength !== null && minLength !== undefined) {
        const len = record.sequence?.length || 0
        if (len < Number(minLength)) return false
      }
      if (maxLength !== null && maxLength !== undefined) {
        const len = record.sequence?.length || 0
        if (len > Number(maxLength)) return false
      }

      if (keyword) {
        const kw = keyword.toLowerCase()
        const meta = (record.metadata || {}) as Record<string, unknown>
        const matchKeyword =
          (record.sampleCode || '').toLowerCase().includes(kw) ||
          (record.name || '').toLowerCase().includes(kw) ||
          (record.species || '').toLowerCase().includes(kw) ||
          (record.strain || '').toLowerCase().includes(kw) ||
          (record.accession || '').toLowerCase().includes(kw) ||
          (record.source || '').toLowerCase().includes(kw) ||
          (record.country || '').toLowerCase().includes(kw) ||
          (record.host || '').toLowerCase().includes(kw) ||
          (record.position || '').toLowerCase().includes(kw) ||
          String(meta.phageOriginalCode || '').toLowerCase().includes(kw) ||
          String(meta.initialHostCode || '').toLowerCase().includes(kw) ||
          String(meta.optimalHostCode || '').toLowerCase().includes(kw) ||
          String(meta.optimalMedium || '').toLowerCase().includes(kw) ||
          String(meta.lifestyle || '').toLowerCase().includes(kw) ||
          String(meta.maxTiter || '').toLowerCase().includes(kw) ||
          String(meta.storageTiter || '').toLowerCase().includes(kw)
        if (!matchKeyword) return false
      }
      if (species) {
        const sp = species.trim().toLowerCase()
        const matches =
          (record.species || '').toLowerCase().includes(sp) ||
          (record.name || '').toLowerCase().includes(sp) ||
          (record.codeGenus || '').toLowerCase().includes(sp)
        if (!matches) return false
      }
      if (
        searchFilters.value.sampleType &&
        normalizeSampleType(record.sampleType) !== normalizeSampleType(searchFilters.value.sampleType)
      ) {
        return false
      }
      if (sequenceType && record.sequenceType !== sequenceType) return false
      if (country && record.country !== country) return false
      if (dateFrom && (record.collectionDate || '') < dateFrom) return false
      if (dateTo && (record.collectionDate || '') > dateTo) return false
      return true
    }))

    // 执行排序
    if (searchFilters.value.sortOrder) {
      const key = searchFilters.value.sortKey as keyof StrainRecord
      const order = searchFilters.value.sortOrder === 'asc' ? 1 : -1

      filteredRecords.value.sort((a: StrainRecord, b: StrainRecord) => {
        const valA = String(a[key] || '')
        const valB = String(b[key] || '')
        return valA.localeCompare(valB, undefined, { numeric: true }) * order
      })
    }
  }

  /** 切换排序状态 */
  function toggleSort(key: string) {
    if (searchFilters.value.sortKey === key) {
      if (searchFilters.value.sortOrder === 'asc') searchFilters.value.sortOrder = 'desc'
      else if (searchFilters.value.sortOrder === 'desc') searchFilters.value.sortOrder = null
      else searchFilters.value.sortOrder = 'asc'
    } else {
      searchFilters.value.sortKey = key
      searchFilters.value.sortOrder = 'asc'
    }
    applyFilters()
  }

  function resetFilters() {
    searchFilters.value = {
      keyword: '',
      species: '',
      sampleType: '',
      sequenceType: '',
      country: '',
      dateFrom: '',
      dateTo: ''
    }
    applyFilters()
  }

  async function searchByCategory(category: string) {
    if (!category) {
      resetFilters()
      return
    }
    try {
      const bridge = getBridge()
      const result = (await bridge.search_strains_by_category(category)) as {
        success?: boolean
        records?: StrainRecord[]
      }
      if (result.success) {
        filteredRecords.value = result.records || []
      } else {
        searchFilters.value.keyword = category
        applyFilters()
      }
    } catch (e) {
      logger.error('Taxonomy search failed', e)
      searchFilters.value.keyword = category
      applyFilters()
    }
  }

  function addRecord(record: Omit<StrainRecord, 'id' | 'addedAt'>) {
    const newRecord: StrainRecord = {
      ...record,
      freezerId: record.freezerId || '',
      shelfId: record.shelfId || '',
      cabinetId: record.cabinetId || '',
      drawerId: record.drawerId || '',
      boxId: record.boxId || '',
      position: record.position || '',
      id: `record_${Date.now()}_${Math.random().toString(36).substring(2, 11)}`,
      addedAt: new Date().toISOString()
    }
    records.value = [...records.value, newRecord]
    invalidateLookupMaps()

    setIsUpdating(true)
    try {
      getBridge().db_save_record(newRecord, () => {
        setIsUpdating(false)
      })
    } catch (err) {
      logger.error('保存新增样本记录失败:', err)
      setIsUpdating(false)
    }

    applyFilters()
    return newRecord
  }

  /** 无物理库位逻辑快速入库（批量写入并在回调完成时自动释放同步护盾） */
  async function addLogicalRecords(recordsToAdd: Array<Partial<StrainRecord>>): Promise<boolean> {
    if (!recordsToAdd.length) return true
    const normalized = recordsToAdd.map((item) => ({
      ...item,
      freezerId: item.freezerId || '',
      shelfId: item.shelfId || '',
      cabinetId: item.cabinetId || '',
      drawerId: item.drawerId || '',
      boxId: item.boxId || '',
      position: item.position || '',
    }))
    try {
      return await addRecords(normalized)
    } finally {
      setIsUpdating(false)
    }
  }

  /** 批量添加样本记录 (带 Promise 支持，用于链式保存) */
  function addRecords(recordsToAdd: Array<Partial<StrainRecord>>): Promise<boolean> {
    if (!recordsToAdd.length) return Promise.resolve(true)

    const now = new Date().toISOString()
    const processedRecords: StrainRecord[] = recordsToAdd.map(data => ({
      id: data.id || Math.random().toString(36).substring(2, 11),
      name: data.name || 'Unknown',
      accession: data.accession || '',
      species: data.species || '',
      strain: data.strain || '',
      sampleType: data.sampleType || 'Other',
      sequenceType: data.sequenceType || 'DNA',
      sequence: data.sequence || '',
      source: data.source || '',
      host: data.host || '',
      country: data.country || '',
      collectionDate: data.collectionDate || '',
      metadata: data.metadata || {},
      freezerId: data.freezerId || '',
      shelfId: data.shelfId || '',
      cabinetId: data.cabinetId || '',
      drawerId: data.drawerId || '',
      boxId: data.boxId || '',
      position: data.position || '',
      sampleCode: data.sampleCode || '',
      codeSource: data.codeSource || '',
      codeCategory: data.codeCategory || '',
      codeGenus: data.codeGenus || '',
      codeSpecies: data.codeSpecies || '',
      codePassage: data.codePassage || 0,
      codeSerial: data.codeSerial || 0,
      addedAt: data.addedAt || now
    }))

    // 1. 同步更本地状态
    records.value = [...records.value, ...processedRecords]
    invalidateLookupMaps()
    applyFilters()

    // 2. 开启护盾并返回保存状态
    setIsUpdating(true)
    return new Promise((resolve) => {
      try {
        const bridge = getBridge()
        bridge.db_save_records_batch(processedRecords, (success: boolean) => {
          if (!success) logger.error('批量保存数据失败')
          // 注意：此处不再执行 setIsUpdating(false)，交给链式调用的终点处理
          resolve(success)
        })
      } catch (e) {
        setIsUpdating(false)
        logger.error('批量保存异常:', e)
        resolve(false)
      }
    })
  }

  function resolveSaveSuccess(
    result: unknown,
    callbackOk: boolean | undefined,
  ): boolean {
    if (result && typeof result === 'object' && 'success' in result) {
      return Boolean((result as { success?: unknown }).success)
    }
    if (typeof result === 'boolean') return result
    if (typeof callbackOk === 'boolean') return callbackOk
    return true
  }

  async function updateRecord(id: string, updates: Partial<StrainRecord>): Promise<number> {
    // 查找当前记录的 sampleCode
    const targetRecord = records.value.find((r: StrainRecord) => r.id === id)
    if (!targetRecord) return 0

    const sampleCode = targetRecord.sampleCode || targetRecord.accession
    const perRecordMetaKeys = [
      'physicalBoxId',
      'tubeSlots',
      'remoteExcelRow',
      'remoteRow',
      'remoteRowIndex',
    ] as const
    const mergeRecord = (record: StrainRecord): StrainRecord => {
      const mergedMeta: Record<string, unknown> = {
        ...(record.metadata || {}),
        ...(updates.metadata || {}),
      }
      for (const key of perRecordMetaKeys) {
        const ownValue = record.metadata?.[key]
        if (ownValue !== undefined) {
          mergedMeta[key] = ownValue
        } else {
          delete mergedMeta[key]
        }
      }
      return {
        ...record,
        ...updates,
        metadata: mergedMeta,
      }
    }

    // 如果有 sampleCode，则同步更新所有同号备份菌株
    if (sampleCode && sampleCode.trim()) {
      const backupRecords = records.value.filter(
        (r: StrainRecord) => (r.sampleCode || r.accession) === sampleCode
      )

      // 批量更新所有同号记录，同时保留各备份管独有的物理位置与远端行号
      const nextRecords = records.value.map((r: StrainRecord) => {
        if ((r.sampleCode || r.accession) === sampleCode) {
          return r.id === id
            ? { ...r, ...updates, metadata: { ...(updates.metadata || {}) } }
            : mergeRecord(r)
        }
        return r
      })

      // 将所有更新的记录保存到数据库
      try {
        const bridge = getBridge()
        const payload = nextRecords.filter(
          (r: StrainRecord) => (r.sampleCode || r.accession) === sampleCode
        )
        const result = await bridge.db_save_records_batch(payload)
        if (!resolveSaveSuccess(result, undefined)) {
          logger.error('同步更新备份菌株失败')
          return 0
        }
      } catch (e) {
        logger.error('同步更新备份菌株失败:', e)
        return 0
      }

      records.value = nextRecords
      if (activeRecord.value && (activeRecord.value.sampleCode || activeRecord.value.accession) === sampleCode) {
        const updatedActive = nextRecords.find((r: StrainRecord) => r.id === activeRecord.value?.id)
        activeRecord.value = updatedActive || { ...activeRecord.value, ...updates }
      }
      invalidateLookupMaps()
      applyFilters()
      return backupRecords.length
    } else {
      // 没有 sampleCode，只更新单条记录
      const nextRecords = records.value.map((r: StrainRecord) =>
        r.id === id ? { ...r, ...updates, metadata: { ...(updates.metadata || {}) } } : r
      )
      const record = nextRecords.find((r: StrainRecord) => r.id === id)
      if (record) {
        try {
          const result = await getBridge().db_save_record(record)
          if (!resolveSaveSuccess(result, undefined)) {
            logger.error('保存菌株记录到后端失败')
            return 0
          }
        } catch (e) {
          logger.error('保存菌株记录到后端失败:', e)
          return 0
        }
      }

      records.value = nextRecords
      if (record && activeRecord.value?.id === id) {
        activeRecord.value = record
      }
      invalidateLookupMaps()
      applyFilters()
      return 1
    }
  }

  function applyDeleteSuccessToLocalState(targetIds: string[], res: StrainDeleteResult) {
    const idsToRemove = res.deletedIds && res.deletedIds.length > 0 ? res.deletedIds : targetIds
    const removeSet = new Set(idsToRemove)
    const beforeCount = records.value.length
    const nextRecords = records.value.filter((r: StrainRecord) => !removeSet.has(r.id))
    const removedLocalCount = beforeCount - nextRecords.length

    records.value = nextRecords
    invalidateLookupMaps()

    const decrementCount =
      typeof res.deletedCount === 'number' && res.deletedCount >= 0
        ? res.deletedCount
        : removedLocalCount
    if (serverTotalCount.value > 0 && decrementCount > 0) {
      serverTotalCount.value = Math.max(0, serverTotalCount.value - decrementCount)
    }

    const nextSelected = new Set(selectedRecords.value)
    for (const delId of removeSet) {
      nextSelected.delete(delId)
    }
    selectedRecords.value = nextSelected

    if (activeRecord.value && removeSet.has(activeRecord.value.id)) {
      activeRecord.value = null
    }
    applyFilters()
  }

  async function removeRecord(id: string): Promise<StrainDeleteResult> {
    const bridge = getBridge()
    const res = await invokeDeleteBridge(
      (cb) => bridge.db_delete_record(id, cb),
      '删除或同步清理远端失败',
    )
    if (!res.success) {
      logger.warn('删除菌株记录失败，保留本地记录:', res.message)
      return res
    }
    applyDeleteSuccessToLocalState([id], res)
    return res
  }

  async function removeRecordsBatch(ids: string[]): Promise<StrainDeleteResult> {
    if (!ids.length) {
      return { success: true, deletedCount: 0, deletedIds: [] }
    }
    const bridge = getBridge()
    const res = await invokeDeleteBridge(
      (cb) => bridge.db_delete_records_batch(ids, cb),
      '批量删除或同步清理远端失败',
    )
    if (!res.success) {
      logger.warn('批量删除菌株记录失败，保留本地记录:', res.message)
      return res
    }
    applyDeleteSuccessToLocalState(ids, res)
    return res
  }

  function toggleSelect(id: string) {
    const next = new Set(selectedRecords.value)
    if (next.has(id)) {
      next.delete(id)
    } else {
      next.add(id)
    }
    selectedRecords.value = next
  }

  /** Shift 键范围选择 */
  function shiftSelectRange(fromId: string, toId: string, allIds: string[]) {
    // 用 indexOf 一次性完成查找 + 存在性判断，避免 includes 的冗余遍历
    const fromIndex = allIds.indexOf(fromId)
    const toIndex = allIds.indexOf(toId)

    if (fromIndex === -1 || toIndex === -1) {
      logger.warn('[shiftSelectRange] ID not found in list, fallback to toggle')
      toggleSelect(toId)
      return
    }

    const startIndex = fromIndex < toIndex ? fromIndex : toIndex
    const endIndex = fromIndex < toIndex ? toIndex : fromIndex

    // 使用缓存的 Map，仅在数据变化时重建
    ensureLookupMaps()
    const recordById = _cachedRecordById!
    const accessionMap = _cachedAccessionMap!

    // 选中范围内的所有记录，并自动包含同 accession 的所有备份
    const idsToAdd = new Set<string>(selectedRecords.value)
    for (let i = startIndex; i <= endIndex; i++) {
      const id = allIds[i]
      if (!id) continue
      idsToAdd.add(id)

      const record = recordById.get(id)
      if (record?.accession) {
        const allBackupIds = accessionMap.get(record.accession)
        if (allBackupIds) {
          for (const bid of allBackupIds) {
            idsToAdd.add(bid)
          }
        }
      }
    }

    selectedRecords.value = idsToAdd
  }

  function selectAll() {
    const next = new Set(selectedRecords.value)
    filteredRecords.value.forEach((r: StrainRecord) => next.add(r.id))
    selectedRecords.value = next
  }

  function selectByIds(ids: string[], mode: 'replace' | 'add' = 'replace'): number {
    const next = mode === 'add' ? new Set(selectedRecords.value) : new Set<string>()
    let matchedCount = 0
    for (const id of ids) {
      if (!id) continue
      if (!next.has(id)) {
        matchedCount += 1
      }
      next.add(id)
    }
    selectedRecords.value = next
    return mode === 'replace' ? next.size : matchedCount
  }

  function invertSelection(ids: string[]) {
    const next = new Set(selectedRecords.value)
    for (const id of ids) {
      if (!id) continue
      if (next.has(id)) {
        next.delete(id)
      } else {
        next.add(id)
      }
    }
    selectedRecords.value = next
  }

  function selectSameBoxRecords(scopeRecords?: StrainRecord[]): number {
    const currentSelected = selectedRecords.value
    if (currentSelected.size === 0) return 0

    const pool = scopeRecords && scopeRecords.length > 0 ? scopeRecords : filteredRecords.value
    const selectedPhysicalBoxes = new Set<string>()
    const selectedLogicalBoxes = new Set<string>()

    for (const rec of records.value) {
      if (!currentSelected.has(rec.id)) continue
      const fId = String(rec.freezerId || '').trim().toLowerCase()
      const bId = String(rec.boxId || '').trim().toLowerCase()
      if (fId && bId) {
        selectedPhysicalBoxes.add(`${fId}|${bId}`)
      }
      const logical = extractLogicalBoxName(rec.position, rec.boxId, rec.metadata).toLowerCase()
      if (logical) {
        selectedLogicalBoxes.add(logical)
      }
    }

    if (selectedPhysicalBoxes.size === 0 && selectedLogicalBoxes.size === 0) {
      return 0
    }

    const next = new Set(currentSelected)
    let added = 0
    for (const rec of pool) {
      const fId = String(rec.freezerId || '').trim().toLowerCase()
      const bId = String(rec.boxId || '').trim().toLowerCase()
      const logical = extractLogicalBoxName(rec.position, rec.boxId, rec.metadata).toLowerCase()
      const matchedPhysical = Boolean(fId && bId && selectedPhysicalBoxes.has(`${fId}|${bId}`))
      const matchedLogical = Boolean(logical && selectedLogicalBoxes.has(logical))
      if ((matchedPhysical || matchedLogical) && !next.has(rec.id)) {
        next.add(rec.id)
        added += 1
      }
    }
    selectedRecords.value = next
    return added
  }

  function clearSelection() {
    selectedRecords.value = new Set()
  }

  async function fetchRecordDetail(id: string): Promise<StrainRecordDetail | null> {
    if (!id) return null
    try {
      const bridge = getBridge()
      if (typeof bridge.getStrainRecord !== 'function') return null
      const res = await bridge.getStrainRecord(id)
      if (res && res.success === false) {
        logger.warn('获取样本详情失败:', res.error)
        return null
      }
      return res
    } catch (err) {
      logger.error('获取样本详情异常:', err)
      return null
    }
  }

  async function loadHostAssays(params?: ListHostAssaysParams): Promise<HostAssayRecord[]> {
    try {
      const bridge = getBridge()
      if (typeof bridge.listHostAssays !== 'function') return []
      const res = await bridge.listHostAssays(params)
      if (res && res.success === false) {
        logger.warn('查询宿主谱测定失败:', res.error)
        return []
      }
      return res?.items || []
    } catch (err) {
      logger.error('查询宿主谱测定异常:', err)
      return []
    }
  }

  async function saveHostAssay(payload: SaveHostAssayPayload): Promise<HostAssayRecord | null> {
    try {
      const bridge = getBridge()
      if (typeof bridge.saveHostAssay !== 'function') return null
      const res = await bridge.saveHostAssay(payload)
      if (res?.success && res.item) {
        return res.item
      }
      logger.warn('保存宿主谱测定失败:', res?.error || res?.detail)
      return null
    } catch (err) {
      logger.error('保存宿主谱测定异常:', err)
      return null
    }
  }

  async function deleteHostAssay(id: string): Promise<boolean> {
    try {
      const bridge = getBridge()
      if (typeof bridge.deleteHostAssay !== 'function') return false
      const res = await bridge.deleteHostAssay(id)
      return Boolean(res?.success)
    } catch (err) {
      logger.error('删除宿主谱测定异常:', err)
      return false
    }
  }

  async function loadLysisLinks(recordId: string): Promise<LysisLinkBundle | null> {
    if (!recordId) return null
    try {
      const bridge = getBridge()
      if (typeof bridge.listLysisLinks !== 'function') return null
      const res = await bridge.listLysisLinks(recordId)
      if (res && res.success === false) {
        logger.warn('查询裂解关联失败:', res.error)
        return null
      }
      return {
        record_id: res?.record_id || recordId,
        as_phage: res?.as_phage || [],
        as_host: res?.as_host || [],
        count: Number(res?.count || 0),
      }
    } catch (err) {
      logger.error('查询裂解关联异常:', err)
      return null
    }
  }

  async function loadLysisLinkSummary(): Promise<LysisLinkSummary | null> {
    try {
      const bridge = getBridge()
      if (typeof bridge.getLysisLinkSummary !== 'function') return null
      const res = await bridge.getLysisLinkSummary()
      if (res && res.success === false) {
        logger.warn('查询裂解关联汇总失败:', res.error)
        return null
      }
      const summary: LysisLinkSummary = {
        as_phage: res?.as_phage || {},
        as_host: res?.as_host || {},
        total_links: Number(res?.total_links || 0),
      }
      state.lysisLinkSummary.value = summary
      return summary
    } catch (err) {
      logger.error('查询裂解关联汇总异常:', err)
      return null
    }
  }

  async function saveLysisLinks(payload: SaveLysisLinksPayload): Promise<SaveLysisLinksResult | null> {
    try {
      const bridge = getBridge()
      if (typeof bridge.saveLysisLinks !== 'function') return null
      const res = await bridge.saveLysisLinks(payload)
      if (res?.success) return res
      logger.warn('保存裂解关联失败:', res?.error)
      return null
    } catch (err) {
      logger.error('保存裂解关联异常:', err)
      return null
    }
  }

  async function deleteLysisLink(assayId: string): Promise<boolean> {
    try {
      const bridge = getBridge()
      if (typeof bridge.deleteLysisLink !== 'function') return false
      const res = await bridge.deleteLysisLink(assayId)
      return Boolean(res?.success)
    } catch (err) {
      logger.error('解除裂解关联异常:', err)
      return false
    }
  }

  async function fetchHostAssayMatrix(params?: GetHostAssayMatrixParams): Promise<HostAssayMatrixData | null> {
    try {
      const bridge = getBridge()
      if (typeof bridge.getHostAssayMatrix !== 'function') return null
      const res = await bridge.getHostAssayMatrix(params)
      if (res && 'success' in res && res.success === false) {
        logger.warn('获取宿主谱矩阵失败:', res.error)
        return null
      }
      return res
    } catch (err) {
      logger.error('获取宿主谱矩阵异常:', err)
      return null
    }
  }

  async function loadAnalysisLinks(params?: ListAnalysisLinksParams): Promise<SampleAnalysisLink[]> {
    try {
      const bridge = getBridge()
      if (typeof bridge.listAnalysisLinks !== 'function') return []
      const res = await bridge.listAnalysisLinks(params)
      if (res && res.success === false) {
        logger.warn('查询样本分析联动失败:', res.error)
        return []
      }
      return res?.items || []
    } catch (err) {
      logger.error('查询样本分析联动异常:', err)
      return []
    }
  }

  async function saveAnalysisLink(payload: SaveAnalysisLinkPayload): Promise<SampleAnalysisLink | null> {
    try {
      const bridge = getBridge()
      if (typeof bridge.saveAnalysisLink !== 'function') return null
      const res = await bridge.saveAnalysisLink(payload)
      if (res?.success && res.item) {
        return res.item
      }
      logger.warn('保存样本分析联动失败:', res?.error || res?.detail)
      return null
    } catch (err) {
      logger.error('保存样本分析联动异常:', err)
      return null
    }
  }

  async function deleteAnalysisLink(id: string): Promise<boolean> {
    try {
      const bridge = getBridge()
      if (typeof bridge.deleteAnalysisLink !== 'function') return false
      const res = await bridge.deleteAnalysisLink(id)
      return Boolean(res?.success)
    } catch (err) {
      logger.error('删除样本分析联动异常:', err)
      return false
    }
  }

  async function loadSampleBatches(sampleId: string): Promise<SampleBatchRecord[]> {
    if (!sampleId) return []
    try {
      const bridge = getBridge()
      if (typeof bridge.listSampleBatches !== 'function') return []
      const res = await bridge.listSampleBatches(sampleId)
      if (res && res.success === false) {
        logger.warn('查询样本批次失败:', res.error)
        return []
      }
      return res?.items || []
    } catch (err) {
      logger.error('查询样本批次异常:', err)
      return []
    }
  }

  async function saveSampleBatch(payload: SaveSampleBatchPayload): Promise<SampleBatchRecord | null> {
    try {
      const bridge = getBridge()
      if (typeof bridge.saveSampleBatch !== 'function') return null
      const res = await bridge.saveSampleBatch(payload)
      if (res?.success && res.item) {
        return res.item
      }
      logger.warn('保存样本批次失败:', res?.error || res?.detail)
      return null
    } catch (err) {
      logger.error('保存样本批次异常:', err)
      return null
    }
  }

  async function deleteSampleBatch(batchId: string): Promise<boolean> {
    try {
      const bridge = getBridge()
      if (typeof bridge.deleteSampleBatch !== 'function') return false
      const res = await bridge.deleteSampleBatch(batchId)
      return Boolean(res?.success)
    } catch (err) {
      logger.error('删除样本批次异常:', err)
      return false
    }
  }

  return {
    applyFilters,
    toggleSort,
    resetFilters,
    searchByCategory,
    addRecord,
    addLogicalRecords,
    addRecords,
    updateRecord,
    removeRecord,
    removeRecordsBatch,
    toggleSelect,
    shiftSelectRange,
    selectAll,
    selectByIds,
    invertSelection,
    selectSameBoxRecords,
    clearSelection,
    fetchRecordDetail,
    loadHostAssays,
    saveHostAssay,
    deleteHostAssay,
    loadLysisLinks,
    loadLysisLinkSummary,
    saveLysisLinks,
    deleteLysisLink,
    fetchHostAssayMatrix,
    loadAnalysisLinks,
    saveAnalysisLink,
    deleteAnalysisLink,
    loadSampleBatches,
    saveSampleBatch,
    deleteSampleBatch,
    async clearAll() {
      const bridge = getBridge()
      await bridge.db_clear_all()
      records.value = []
      invalidateLookupMaps()
      applyFilters()
    }
  }
}
