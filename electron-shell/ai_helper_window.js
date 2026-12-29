/**
 * NCBI Bio-Station — Electron 内置专用 AI 协作窗口
 *
 * 替代原独立 C# WinForms + WebView2 HelperHost.cs，零额外 336MB 运行时依赖。
 * 安全约束：
 * - 使用独立持久 session partition ('persist:detection-ai-helper')，隔离用户主窗口 Cookie
 * - 强制 nodeIntegration: false、contextIsolation: true、sandbox: true
 * - 外部平台 URL 经 security_utils.js:isAllowedExternalUrl 校验（仅允许 HTTPS）
 * - 空闲 10 分钟自动回收，主进程退出时销毁全部窗口
 */
'use strict';

const fs = require('fs');
const path = require('path');
const http = require('http');
const { BrowserWindow } = require('electron');
const { isAllowedExternalUrl } = require('./security_utils');

const PARTITION = 'persist:detection-ai-helper';
const IDLE_TIMEOUT_MS = 10 * 60 * 1000;
const TASK_TIMEOUT_MS = 3 * 60 * 1000;
const POLL_INTERVAL_MS = 2000;

function postLocalJson(apiPort, apiPath, token, payload) {
    return new Promise((resolve, reject) => {
        const body = JSON.stringify(payload);
        const req = http.request(
            {
                hostname: '127.0.0.1',
                port: apiPort,
                path: apiPath,
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Content-Length': Buffer.byteLength(body),
                    'X-Report-Token': token || '',
                },
                timeout: 15000,
            },
            (res) => {
                let raw = '';
                res.on('data', (chunk) => { raw += chunk; });
                res.on('end', () => {
                    try {
                        resolve({ status: res.statusCode || 0, data: raw ? JSON.parse(raw) : {} });
                    } catch (_err) {
                        resolve({ status: res.statusCode || 0, data: { raw } });
                    }
                });
            }
        );
        req.on('error', reject);
        req.on('timeout', () => {
            req.destroy(new Error('回传本地服务超时'));
        });
        req.write(body);
        req.end();
    });
}

class AiHelperWindowManager {
    constructor({ getProjectRoot, getApiPort }) {
        this.getProjectRoot = getProjectRoot;
        this.getApiPort = getApiPort;
        this.win = null;
        this.idleTimer = null;
        this.activeTaskId = null;
        this.lastStatus = { open: false, platformId: '', busy: false, message: '待机' };
    }

    _readDriverSource() {
        const root = this.getProjectRoot();
        const driverPath = path.join(root, 'src', 'resources', 'detection_report', 'driver.js');
        if (!fs.existsSync(driverPath)) {
            throw new Error('未找到 AI 窗口驱动脚本 driver.js');
        }
        return fs.readFileSync(driverPath, 'utf-8');
    }

    _readExtractorSource() {
        const root = this.getProjectRoot();
        const extPath = path.join(root, 'src', 'resources', 'detection_report', 'browser_extension', 'extractor.js');
        if (!fs.existsSync(extPath)) {
            throw new Error('未找到 AI 回复提取脚本 extractor.js');
        }
        return fs.readFileSync(extPath, 'utf-8');
    }

    _resetIdleTimer() {
        if (this.idleTimer) clearTimeout(this.idleTimer);
        this.idleTimer = setTimeout(() => {
            if (!this.activeTaskId && this.win && !this.win.isDestroyed()) {
                this.close();
            }
        }, IDLE_TIMEOUT_MS);
    }

    _ensureWindow({ visible = true, title = 'AI 协作窗口' } = {}) {
        if (this.win && !this.win.isDestroyed()) {
            if (visible && !this.win.isVisible()) {
                this.win.show();
                this.win.focus();
            }
            this._resetIdleTimer();
            return this.win;
        }
        const win = new BrowserWindow({
            width: 1120,
            height: 780,
            show: visible,
            title,
            autoHideMenuBar: true,
            webPreferences: {
                partition: PARTITION,
                nodeIntegration: false,
                contextIsolation: true,
                sandbox: true,
            },
        });
        win.webContents.setWindowOpenHandler(({ url }) => {
            if (isAllowedExternalUrl(url)) {
                win.loadURL(url).catch(() => { /* 忽略导航中断 */ });
            }
            return { action: 'deny' };
        });
        win.on('closed', () => {
            this.win = null;
            this.activeTaskId = null;
            this.lastStatus = { open: false, platformId: '', busy: false, message: '窗口已关闭' };
        });
        this.win = win;
        this._resetIdleTimer();
        return win;
    }

    async openLoginWindow(platformId, url) {
        if (!isAllowedExternalUrl(url) || !String(url).startsWith('https://')) {
            throw new Error('仅允许打开 HTTPS 的 AI 平台地址');
        }
        const win = this._ensureWindow({ visible: true, title: `AI 登录与协作 - ${platformId}` });
        await win.loadURL(url);
        this.lastStatus = { open: true, platformId: String(platformId || ''), busy: false, message: '已打开登录窗口' };
        return { ok: true, status: this.lastStatus };
    }

    async runBackgroundTask({ platformId, url, taskId, prompt, isProbe, token }) {
        if (!isAllowedExternalUrl(url) || !String(url).startsWith('https://')) {
            throw new Error('仅允许访问 HTTPS 的 AI 平台地址');
        }
        if (!prompt || !taskId) {
            throw new Error('缺少任务编号或提示词');
        }
        if (this.activeTaskId) {
            throw new Error('专用 AI 窗口正在处理其他任务，请稍候');
        }
        const apiPort = this.getApiPort();
        if (!apiPort) {
            throw new Error('后端服务端口尚未就绪');
        }

        this.activeTaskId = taskId;
        this.lastStatus = { open: true, platformId: String(platformId || ''), busy: true, message: '正在加载目标网页...' };
        const win = this._ensureWindow({ visible: false, title: `AI 协作 - ${platformId}` });

        try {
            await win.loadURL(url);
            const driverSrc = this._readDriverSource();
            const extractorSrc = this._readExtractorSource();
            await win.webContents.executeJavaScript(`${driverSrc}\n${extractorSrc}\ntrue;`, true);

            const readyState = await win.webContents.executeJavaScript(
                'typeof QingchiDriver === "function" ? QingchiDriver("state", {}) : { ready: false, attention: "驱动未加载" }',
                true
            );
            if (!readyState || !readyState.ready) {
                this.win.show();
                this.win.focus();
                const reason = (readyState && readyState.attention) || '请先在弹出的窗口中完成登录或人机验证';
                this.lastStatus = { open: true, platformId, busy: false, message: reason };
                return { ok: false, needsLogin: true, message: reason };
            }

            const sendPlan = await win.webContents.executeJavaScript(
                `QingchiDriver("send", ${JSON.stringify({ prompt })})`,
                true
            );
            if (sendPlan && sendPlan.needs_input) {
                const dbg = win.webContents.debugger;
                try {
                    if (!dbg.isAttached()) dbg.attach('1.3');
                    await dbg.sendCommand('Input.insertText', { text: String(prompt) });
                    await new Promise((r) => setTimeout(r, 350));
                    const clickPlan = await win.webContents.executeJavaScript(
                        `QingchiDriver("send", ${JSON.stringify({ prompt })})`,
                        true
                    );
                    if (clickPlan && clickPlan.clicked && typeof clickPlan.x === 'number' && typeof clickPlan.y === 'number') {
                        await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mousePressed', x: clickPlan.x, y: clickPlan.y, button: 'left', clickCount: 1 });
                        await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mouseReleased', x: clickPlan.x, y: clickPlan.y, button: 'left', clickCount: 1 });
                    }
                } finally {
                    if (dbg.isAttached()) dbg.detach();
                }
            }

            this.lastStatus = { open: true, platformId, busy: true, message: '已发送提示词，等待回复稳定...' };
            const started = Date.now();
            let lastSignature = '';
            let stableSince = 0;

            while (Date.now() - started < TASK_TIMEOUT_MS) {
                if (!this.win || this.win.isDestroyed()) {
                    throw new Error('AI 协作窗口被提前关闭');
                }
                await new Promise((r) => setTimeout(r, POLL_INTERVAL_MS));
                const extracted = await win.webContents.executeJavaScript(
                    'typeof QingchiCollector !== "undefined" ? QingchiCollector.extract(document, location.hostname) : null',
                    true
                );
                if (!extracted || !extracted.text) continue;
                const sig = `${extracted.task_id || ''}\n${extracted.text}`;
                if (sig !== lastSignature) {
                    lastSignature = sig;
                    stableSince = Date.now();
                    continue;
                }
                if (!extracted.busy && Date.now() - stableSince >= 4500) {
                    const currentUrl = win.webContents.getURL();
                    const resp = await postLocalJson(
                        apiPort,
                        '/api/other_tools/detection_report/ai/bridge/capture',
                        token,
                        { text: extracted.text, url: currentUrl, task_id: taskId }
                    );
                    this.lastStatus = {
                        open: true,
                        platformId,
                        busy: false,
                        message: isProbe ? (resp.data.message || '探针回包已提交') : '回复已自动回传工作台',
                    };
                    return { ok: resp.status >= 200 && resp.status < 300, result: resp.data };
                }
            }
            this.lastStatus = { open: true, platformId, busy: false, message: '等待回复超时，请在窗口内检查状态' };
            return { ok: false, message: '等待回复超时' };
        } finally {
            this.activeTaskId = null;
            this._resetIdleTimer();
        }
    }

    getStatus() {
        return {
            ...this.lastStatus,
            open: Boolean(this.win && !this.win.isDestroyed()),
            busy: Boolean(this.activeTaskId),
        };
    }

    close() {
        if (this.idleTimer) {
            clearTimeout(this.idleTimer);
            this.idleTimer = null;
        }
        this.activeTaskId = null;
        if (this.win && !this.win.isDestroyed()) {
            this.win.close();
        }
        this.win = null;
        return { ok: true };
    }
}

function registerAiHelperIpc(ipcMain, { getProjectRoot, getApiPort, validateSender }) {
    const manager = new AiHelperWindowManager({ getProjectRoot, getApiPort });

    ipcMain.handle('aiHelper:open', async (event, payload) => {
        if (!validateSender(event.senderFrame)) return { ok: false, message: '未授权的调用来源' };
        const { platformId, url } = payload || {};
        return manager.openLoginWindow(platformId, url);
    });

    ipcMain.handle('aiHelper:runTask', async (event, payload) => {
        if (!validateSender(event.senderFrame)) return { ok: false, message: '未授权的调用来源' };
        return manager.runBackgroundTask(payload || {});
    });

    ipcMain.handle('aiHelper:status', (event) => {
        if (!validateSender(event.senderFrame)) return { open: false, busy: false, message: '未授权' };
        return manager.getStatus();
    });

    ipcMain.handle('aiHelper:close', (event) => {
        if (!validateSender(event.senderFrame)) return { ok: false };
        return manager.close();
    });

    return manager;
}

module.exports = { AiHelperWindowManager, registerAiHelperIpc };
