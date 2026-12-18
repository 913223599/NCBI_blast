/**
 * BLAST 分析状态管理 (Pinia Store)
 */
import { ref, computed } from 'vue'
import { defineStore } from 'pinia'

/** BLAST 参数 */
export interface BlastParams {
    program: string
    database: string
    evalue: number
    maxHits: number
    matrix: string
    gapOpen: number
    gapExtend: number
    threads: number
    filterLowComplexity: boolean
}

/** BLAST 任务 */
export interface BlastTask {
    taskId: string
    fileName: string
    status: string
    progress: number
    startTime: string
    endTime?: string
}

/** BLAST 结果行 */
export interface BlastHit {
    /** 实验室原始编号 / 样本编号（导出前可编辑，送保藏直接拉取） */
    originalCode?: string
    queryTitle: string
    hitTitle: string
    /** 共识投票识别的物种名 */
    speciesName: string
    /** 种属 · 菌株 */
    genusStrain: string
    /** 基因来源，如 16S ribosomal RNA gene */
    geneSource: string
    /** 序列类型 */
    seqType: string
    /** 宿主信息 */
    host: string
    /** 比对长度 */
    alignLen: string
    identity: number
    evalue: string
    accession: string
    translatedName?: string | null
    /** 是否强制显示原文（即使已有译文） */
    showOriginal?: boolean
    /** 是否正在翻译中（用于 UI 加载动画） */
    isTranslating?: boolean
    consensusList?: { name: string; pct: number; translated?: string }[]
    /** 查看详情所用的结果 CSV 路径 */
    csvFile?: string
    /** 可视化所用的 XML 路径 */
    xmlFile?: string
    /** 原始序列内容 */
    rawSequence?: string
    /** 序列状态: pending, success, no_hits */
    status?: string
    /** 本地 PhageScope 2.1 噬菌体分类/宿主/vOTU 富化信息（仅命中本地噬菌体库时存在） */
    phagescopeIctv?: {
        ictv_id?: string
        taxonomy?: string
        family?: string
        subfamily?: string
        genus?: string
        species?: string
    } | null
    phagescopeHost?: string
    phagescopeVotu?: {
        votu_id?: string
        votu_size?: number
        is_representative?: boolean
    } | null
}

export const useBlastStore = defineStore('blast', () => {
    /* -------- 分析目标模式 (单株鉴定 vs 多样性鉴定) -------- */
    const analysisTarget = ref<'isolate' | 'diversity'>('isolate')

    /* -------- 输入 -------- */
    const inputMode = ref<'file' | 'text'>('file')
    const files = ref<string[]>([])
    const queryText = ref('')

    /* -------- 参数 -------- */
    const params = ref<BlastParams>({
        program: 'blastn',
        database: 'ncbi_16s',
        evalue: 0.05,
        maxHits: 50,
        matrix: 'BLOSUM62',
        gapOpen: 11,
        gapExtend: 1,
        threads: 12,
        filterLowComplexity: true
    })

    /* -------- 任务 -------- */
    const tasks = ref<BlastTask[]>([])
    const activeTaskId = ref<string | null>(null)

    /* -------- 结果 -------- */
    const results = ref<BlastHit[]>([]) // 使用标准 ref 以支持行内状态（翻译切换/加载动画）
    const resultTitle = ref('分析结果')

    /* -------- 历史面板可见 -------- */
    const historyVisible = ref(false)

    /* -------- 计算属性 -------- */
    const fileCount = computed(() => files.value.length)
    const hasInput = computed(() => {
        return inputMode.value === 'file'
            ? files.value.length > 0
            : queryText.value.trim().length > 0
    })

    /* -------- 操作 -------- */
    function setAnalysisTarget(target: 'isolate' | 'diversity'): void {
        analysisTarget.value = target
    }

    function switchInputMode(mode: 'file' | 'text'): void {
        inputMode.value = mode
    }

    function sortFiles(): void {
        files.value.sort((a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' }))
    }

    function addFile(filePath: string): void {
        if (!files.value.includes(filePath)) {
            files.value.push(filePath)
            sortFiles()
        }
    }

    function addFiles(filePaths: string[]): void {
        let changed = false
        filePaths.forEach(path => {
            if (!files.value.includes(path)) {
                files.value.push(path)
                changed = true
            }
        })
        if (changed) sortFiles()
    }

    function removeFile(filePath: string): void {
        files.value = files.value.filter(fileItem => fileItem !== filePath)
    }

    function clearFiles(): void {
        files.value = []
    }

    function toggleHistory(): void {
        historyVisible.value = !historyVisible.value
    }

    function addTask(task: BlastTask): void {
        tasks.value.unshift(task)
        activeTaskId.value = task.taskId
        results.value = [] // 切换到新任务时清空旧结果，为流式更新腾位
    }

    function updateTaskStatus(taskId: string, status: BlastTask['status'], progress?: number): void {
        const task = tasks.value.find(taskItem => taskItem.taskId === taskId)
        if (task) {
            task.status = status
            if (progress !== undefined) task.progress = progress
            if (status === 'done' || status === 'error') {
                task.endTime = new Date().toISOString()
            }
        }
    }

    function setResults(hits: BlastHit[], title?: string): void {
        results.value = hits
        if (title) resultTitle.value = title
    }

    function clearHistory(): void {
        tasks.value = []
        activeTaskId.value = null
    }

    function setActiveTask(taskId: string): void {
        if (activeTaskId.value !== taskId) {
            activeTaskId.value = taskId
            results.value = [] // Clear results while loading
            resultTitle.value = '分析结果 (加载中...)'
        }
    }

    function removeTask(taskId: string): void {
        tasks.value = tasks.value.filter(t => t.taskId !== taskId)
        if (activeTaskId.value === taskId) {
            activeTaskId.value = null
            results.value = []
            resultTitle.value = '分析结果'
        }
    }

    function updateTranslation(original: string, translated: string): void {
        if (!original || !translated || original === translated) return

        // 1. 如果传入的是复合共识字符串 (如 "Species A(80%), Species B(20%)")，自动拆解为原子项分别更新
        const consensusRegex = /([^,()]+)\s*\(\s*(\d+)%\s*\)/g
        if (original.includes('(') && original.includes('%)') && translated.includes('(') && translated.includes('%)')) {
            const origMatches = Array.from(original.matchAll(consensusRegex))
            const transMatches = Array.from(translated.matchAll(consensusRegex))
            if (origMatches.length > 0 && origMatches.length === transMatches.length) {
                origMatches.forEach((m, idx) => {
                    const origSub = m[1]?.trim() ?? ''
                    const transSub = transMatches[idx]?.[1]?.trim() ?? ''
                    if (origSub && transSub && origSub !== transSub) {
                        updateSingleTerm(origSub, transSub)
                    }
                })
            }
        }

        // 2. 执行单项/主词条更新
        updateSingleTerm(original.trim(), translated.trim())
    }

    function updateSingleTerm(orig: string, trans: string): void {
        if (!orig || !trans || orig === trans) return

        let changedAny = false
        const norm = (s: string) => s.trim().toLowerCase().replace(/\.+$/, '')
        const origNorm = norm(orig)

        results.value.forEach(hit => {
            // A. 完全精确匹配 / 忽略大小写及末尾点号匹配
            if (hit.speciesName && norm(hit.speciesName) === origNorm) {
                if (hit.translatedName !== trans) {
                    hit.translatedName = trans
                    hit.showOriginal = false
                    changedAny = true
                }
            }

            // B. 结构化共识列表驱动重组 (支持容错归一化比对)
            if (hit.consensusList && hit.consensusList.length > 0) {
                let hitMatched = false
                hit.consensusList.forEach((c) => {
                    if (c.name && norm(c.name) === origNorm) {
                        c.translated = trans
                        hitMatched = true
                    }
                })

                if (hitMatched) {
                    // 基于所有已翻译/未翻译的 consensus 项重新组合出完整字符串
                    const reassembled = hit.consensusList
                        .map((c) => `${c.translated || c.name}(${c.pct}%)`)
                        .join(', ')
                    
                    if (hit.translatedName !== reassembled) {
                        hit.translatedName = reassembled
                        hit.showOriginal = false
                        changedAny = true
                    }
                }
            } 
            
            // C. 兜底逻辑：对于包含该词条的自由复合文本进行精准词界替换
            if (hit.speciesName && hit.speciesName.toLowerCase().includes(orig.toLowerCase())) {
                if (!hit.translatedName) hit.translatedName = hit.speciesName
                
                const escaped = orig.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
                const regex = new RegExp(`(^|[,(;\\s])${escaped}(?=[,);\\s]|$)`, 'gi')
                
                const prevTrans = hit.translatedName
                hit.translatedName = hit.translatedName.replace(regex, `$1${trans}`)
                
                if (prevTrans !== hit.translatedName) {
                    hit.showOriginal = false
                    changedAny = true
                }
            }
        })

        if (changedAny) {
            results.value = [...results.value]
        }
    }

    interface BlastSingleHitItem {
        title?: string
        species?: string
        genus?: string
        strain?: string
        gene_source?: string
        gene_type?: string
        seq_type?: string
        host?: string
        align_len?: string
        similarity?: string
        evalue?: string | number
        acc?: string
        consensusList?: { name: string; pct: number; translated?: string }[]
    }

    interface BlastSingleResultPayload {
        task_id: string
        result?: {
            sequence_id?: string
            status?: string
            data?: BlastSingleHitItem[]
            csv_file?: string
            xml_file?: string
            raw_sequence?: string
        }
    }

    function appendSingleResult(resultObj: BlastSingleResultPayload): void {
        const taskId = resultObj.task_id
        if (activeTaskId.value !== taskId) return // Only update currently viewed task

        const resData = resultObj.result
        if (!resData) return
        
        const queryId = resData.sequence_id || '未知序列'
        const existingIdx = results.value.findIndex(h => h.queryTitle === queryId)
        
        if (resData.status === 'pending' || resData.status === 'running') {
            if (existingIdx === -1) {
                results.value = [...results.value, {
                    queryTitle: queryId,
                    hitTitle: '',
                    speciesName: '等待比对...',
                    genusStrain: '',
                    geneSource: '',
                    seqType: '',
                    host: '',
                    alignLen: '',
                    identity: 0,
                    evalue: '-',
                    accession: '-',
                    translatedName: null
                }]
                resultTitle.value = `分析结果 (共 ${results.value.length} 项)`
            }
            return
        }
        
        let updatedHit: BlastHit
        const bestHit = resData.data?.[0]
        if (bestHit) {
            updatedHit = {
                queryTitle: queryId,
                hitTitle: bestHit.title || '',
                speciesName: bestHit.species || 'Unknown',
                genusStrain: [bestHit.genus, bestHit.strain].filter(Boolean).join(' · ') || '',
                geneSource: bestHit.gene_source || bestHit.gene_type || '',
                seqType: bestHit.seq_type || '',
                host: bestHit.host || '',
                alignLen: bestHit.align_len || '',
                identity: parseFloat(bestHit.similarity || '0') || 0,
                evalue: String(bestHit.evalue || 'N/A'),
                accession: bestHit.acc || 'N/A',
                translatedName: null,
                consensusList: bestHit.consensusList || [],
                csvFile: resData.csv_file || '',
                xmlFile: resData.xml_file || '',
                rawSequence: resData.raw_sequence || ''
            }
        } else {
             // Finished but no hits
             updatedHit = {
                queryTitle: queryId,
                hitTitle: '',
                speciesName: '未找到匹配项 (No Hits)',
                genusStrain: '',
                geneSource: '',
                seqType: '',
                host: '',
                alignLen: '',
                identity: 0,
                evalue: '-',
                accession: '-',
                translatedName: null
             }
        }

        if (existingIdx !== -1) {
             results.value = results.value.map((h, i) => i === existingIdx ? updatedHit : h)
        } else {
             results.value = [...results.value, updatedHit]
        }
        resultTitle.value = `分析结果 (共 ${results.value.length} 项)`
    }

    // 自动化同步已禁用

    return {
        analysisTarget, setAnalysisTarget,
        inputMode, files, queryText,
        params,
        tasks, activeTaskId,
        results, resultTitle,
        historyVisible,
        fileCount, hasInput,
        switchInputMode, addFile, addFiles, removeFile, clearFiles,
        toggleHistory, addTask, updateTaskStatus,
        setResults, clearHistory, setActiveTask, appendSingleResult,
        updateTranslation,
        removeTask
    }
})
