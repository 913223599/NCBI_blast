/**
 * NCBI Bio-Station — Electron Preload Script
 * 
 * 安全地将 Electron IPC 功能暴露给渲染进程（Vue 前端）。
 * 遵循 Context Isolation 最佳实践：
 * - 通过 contextBridge 暴露白名单 API
 * - 不暴露 Node.js 或 Electron 原始模块
 */

const { contextBridge, ipcRenderer, webUtils } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
    /** 获取拖拽文件的真实路径 (解决 Context Isolation 限制) */
    getPathForFile: (file) => webUtils.getPathForFile(file),

    // ─── 文件对话框 ──────────────────────────────
    /** 
     * 打开文件对话框
     * @param {Object} options - {title, filters, properties}
     * @returns {Promise<string[]|null>}
     */
    openFileDialog: (options) => ipcRenderer.invoke('dialog:openFile', options),

    /** 
     * 保存文件对话框
     * @param {Object} options - {title, defaultPath, filters}  
     * @returns {Promise<string|null>}
     */
    saveFileDialog: (options) => ipcRenderer.invoke('dialog:saveFile', options),

    // ─── Shell 操作 ──────────────────────────────
    /** 打开外部 URL */
    openExternal: (url) => ipcRenderer.invoke('shell:openExternal', url),

    /** 打开文件夹 */
    openPath: (dirPath) => ipcRenderer.invoke('shell:openPath', dirPath),

    // ─── 文件系统 ────────────────────────────────
    /** 读取文件内容 */
    readFile: (filePath) => ipcRenderer.invoke('fs:readFile', filePath),

    /** 写入文件 (文本) */
    writeFile: (filePath, content) => ipcRenderer.invoke('fs:writeFile', filePath, content),

    /** 写入二进制文件 (Base64) */
    writeBinaryFile: (filePath, base64Data) => ipcRenderer.invoke('fs:writeBinaryFile', filePath, base64Data),

    // ─── 应用信息 ────────────────────────────────
    /** 获取 Python API 端口号 */
    getApiPort: () => ipcRenderer.invoke('app:getApiPort'),

    /** 获取项目根路径 */
    getProjectRoot: () => ipcRenderer.invoke('app:getProjectRoot'),

    /** 获取启动阶段 Python 依赖预检告警 */
    getPreflightWarnings: () => ipcRenderer.invoke('app:getPreflightWarnings'),

    /** 安全重启应用 */
    relaunchApp: () => ipcRenderer.invoke('app:relaunch'),

    /** 监听主进程发起的关闭软件二次确认请求 */
    onCloseRequested: (callback) => {
        const listener = () => {
            if (typeof callback === 'function') {
                callback();
            }
        };
        ipcRenderer.on('app:request-close-confirm', listener);
        return () => ipcRenderer.removeListener('app:request-close-confirm', listener);
    },

    /** 通知主进程前端已接管退出二次确认弹窗 */
    ackCloseRequest: () => ipcRenderer.send('app:close-confirm-ack'),

    /** 回传用户退出二次确认选择（true 确认关闭，false 继续使用） */
    confirmAppClose: (shouldClose) => ipcRenderer.invoke('app:confirmClose', Boolean(shouldClose)),

    // ─── 内置专用 AI 协作窗口 ─────────────────────
    aiHelper: {
        open: (payload) => ipcRenderer.invoke('aiHelper:open', payload),
        runTask: (payload) => ipcRenderer.invoke('aiHelper:runTask', payload),
        status: () => ipcRenderer.invoke('aiHelper:status'),
        close: () => ipcRenderer.invoke('aiHelper:close'),
    },

    // ─── 统一 AI 网关多平台隔离执行器池 ────────────
    aiGateway: {
        openLogin: (payload) => ipcRenderer.invoke('aiGateway:openLogin', payload),
        startWorker: (payload) => ipcRenderer.invoke('aiGateway:startWorker', payload),
        stopWorker: (payload) => ipcRenderer.invoke('aiGateway:stopWorker', payload),
        status: () => ipcRenderer.invoke('aiGateway:status'),
    },
});
