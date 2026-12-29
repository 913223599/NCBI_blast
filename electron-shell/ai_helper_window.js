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
const GATEWAY_STABLE_MS = 8000;
const GATEWAY_HEARTBEAT_MS = 15000;
const GATEWAY_IDLE_POLL_MS = 2500;

const GATEWAY_PLATFORMS = Object.freeze({
    web_chatgpt: { id: 'web_chatgpt', label: 'ChatGPT', url: 'https://chatgpt.com/', host: 'chatgpt.com' },
    web_gemini: { id: 'web_gemini', label: 'Gemini', url: 'https://gemini.google.com/app', host: 'gemini.google.com' },
    web_deepseek: { id: 'web_deepseek', label: 'DeepSeek', url: 'https://chat.deepseek.com/', host: 'chat.deepseek.com' },
    web_qianwen: { id: 'web_qianwen', label: '千问', url: 'https://www.qianwen.com/', host: 'www.qianwen.com' },
    web_kimi: { id: 'web_kimi', label: 'Kimi', url: 'https://www.kimi.com/', host: 'www.kimi.com' },
    web_doubao: { id: 'web_doubao', label: '豆包', url: 'https://www.doubao.com/chat/', host: 'www.doubao.com' },
    web_yuanbao: { id: 'web_yuanbao', label: '腾讯元宝', url: 'https://yuanbao.tencent.com/', host: 'yuanbao.tencent.com' },
});

const _PLATFORM_ALIASES = Object.freeze({
    qwen: 'web_qianwen',
    web_qwen: 'web_qianwen',
    qianwen: 'web_qianwen',
    deepseek: 'web_deepseek',
    kimi: 'web_kimi',
    doubao: 'web_doubao',
    yuanbao: 'web_yuanbao',
    gemini: 'web_gemini',
    chatgpt: 'web_chatgpt',
});

function postLocalJson(apiPort, apiPath, token, payload, useBearer = false) {
    return new Promise((resolve, reject) => {
        const body = JSON.stringify(payload || {});
        const headers = {
            'Content-Type': 'application/json',
            'Content-Length': Buffer.byteLength(body),
        };
        if (token) {
            if (useBearer) {
                headers.Authorization = `Bearer ${token}`;
                headers['X-Gateway-Token'] = token;
            } else {
                headers['X-Report-Token'] = token;
            }
        }
        const req = http.request(
            {
                hostname: '127.0.0.1',
                port: apiPort,
                path: apiPath,
                method: 'POST',
                headers,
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

function extractMarker(prompt) {
    const match = String(prompt || '').match(/AIGW-[A-Za-z0-9_-]+/);
    return match ? match[0] : '';
}

function buildWirePrompt(taskId, prompt) {
    const rawPrompt = String(prompt || '');
    const existing = extractMarker(rawPrompt);
    if (existing) {
        return { marker: existing, wirePrompt: rawPrompt };
    }
    const marker = `AIGW-${String(taskId || '')}`;
    const wirePrompt = `【网关任务 ${marker}】\n此标识仅用于关联任务，回答仍须遵循下面原始任务要求的格式。\n\n${rawPrompt}`;
    return { marker, wirePrompt };
}

function resolvePlatformPartition(platformId) {
    const raw = String(platformId || '').trim().toLowerCase();
    const mapped = _PLATFORM_ALIASES[raw] || (GATEWAY_PLATFORMS[raw] ? raw : '');
    if (mapped && GATEWAY_PLATFORMS[mapped]) {
        return `persist:ai-gateway-${mapped}`;
    }
    return PARTITION;
}

function sleepMs(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

class AiHelperWindowManager {
    constructor({ getProjectRoot, getApiPort }) {
        this.getProjectRoot = getProjectRoot;
        this.getApiPort = getApiPort;
        this.win = null;
        this.winPartition = '';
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

    _ensureWindow({ visible = true, title = 'AI 协作窗口', partition = PARTITION } = {}) {
        if (this.win && !this.win.isDestroyed()) {
            if (this.winPartition === partition) {
                if (visible && !this.win.isVisible()) {
                    this.win.show();
                    this.win.focus();
                }
                this._resetIdleTimer();
                return this.win;
            }
            this.win.close();
            this.win = null;
            this.winPartition = '';
        }
        const win = new BrowserWindow({
            width: 1120,
            height: 780,
            show: visible,
            title,
            autoHideMenuBar: true,
            webPreferences: {
                partition,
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
            this.winPartition = '';
            this.activeTaskId = null;
            this.lastStatus = { open: false, platformId: '', busy: false, message: '窗口已关闭' };
        });
        this.win = win;
        this.winPartition = partition;
        this._resetIdleTimer();
        return win;
    }

    async openLoginWindow(platformId, url) {
        if (!isAllowedExternalUrl(url) || !String(url).startsWith('https://')) {
            throw new Error('仅允许打开 HTTPS 的 AI 平台地址');
        }
        const partition = resolvePlatformPartition(platformId);
        const win = this._ensureWindow({ visible: true, title: `AI 登录与协作 - ${platformId}`, partition });
        await win.loadURL(url);
        this.lastStatus = { open: true, platformId: String(platformId || ''), busy: false, message: '已打开登录窗口' };
        return { ok: true, status: this.lastStatus };
    }

    async _ensureScripts(win, driverSrc, extractorSrc) {
        const loaded = await win.webContents.executeJavaScript(
            'typeof QingchiDriver === "function" && typeof QingchiCollector !== "undefined"',
            true
        ).catch(() => false);
        if (!loaded) {
            await win.webContents.executeJavaScript(`${driverSrc}\n${extractorSrc}\ntrue;`, true);
        }
    }

    async _waitForReadyState(win, platformId, driverSrc, extractorSrc) {
        const spaDeadline = Date.now() + 20000;
        let readyState = { ready: false, attention: '网页加载中...' };
        let shownForLogin = false;
        let loginDeadline = 0;

        while (true) {
            if (!this.win || this.win.isDestroyed()) {
                throw new Error('AI 协作窗口被提前关闭');
            }
            await this._ensureScripts(win, driverSrc, extractorSrc);
            readyState = await win.webContents.executeJavaScript(
                'typeof QingchiDriver === "function" ? QingchiDriver("state", {}) : { ready: false, attention: "驱动未加载" }',
                true
            ).catch(() => ({ ready: false, attention: '网页正在跳转...' }));

            if (readyState && readyState.ready) {
                return { ready: true, readyState };
            }
            const needsHuman = Boolean(
                readyState && (readyState.login_required || /验证|登录/.test(String(readyState.attention || '')))
            );
            if ((needsHuman || Date.now() >= spaDeadline) && !shownForLogin) {
                shownForLogin = true;
                loginDeadline = Date.now() + 90000;
                win.show();
                win.focus();
                this.lastStatus = {
                    open: true,
                    platformId,
                    busy: true,
                    message: (readyState && readyState.attention) || '请在弹出窗口中完成登录或人机验证，完成后自动继续',
                };
            }
            if (shownForLogin && Date.now() >= loginDeadline) {
                return { ready: false, readyState };
            }
            await sleepMs(1000);
        }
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
        const partition = resolvePlatformPartition(platformId);
        const win = this._ensureWindow({ visible: false, title: `AI 协作 - ${platformId}`, partition });

        try {
            await win.loadURL(url);
            const driverSrc = this._readDriverSource();
            const extractorSrc = this._readExtractorSource();
            const { ready, readyState } = await this._waitForReadyState(win, platformId, driverSrc, extractorSrc);
            if (!ready) {
                const reason = (readyState && readyState.attention) || '请先在弹出的窗口中完成登录或人机验证';
                this.lastStatus = { open: true, platformId, busy: false, message: reason };
                return { ok: false, needsLogin: true, message: reason };
            }

            let sentConfirmed = false;
            const currentHost = (() => {
                try { return new URL(win.webContents.getURL() || url).hostname; } catch (_e) { return ''; }
            })();
            const dbg = win.webContents.debugger;
            try {
                for (let attempt = 0; attempt < 6; attempt += 1) {
                    await this._ensureScripts(win, driverSrc, extractorSrc);
                    const plan = await win.webContents.executeJavaScript(
                        `QingchiDriver("send", ${JSON.stringify({ prompt })})`,
                        true
                    );
                    if (plan && plan.already_sent) {
                        sentConfirmed = true;
                        break;
                    }
                    if (plan && plan.needs_input) {
                        if (!dbg.isAttached()) dbg.attach('1.3');
                        await dbg.sendCommand('Input.insertText', { text: String(prompt) });
                        await sleepMs(500);
                        continue;
                    }
                    if (plan && plan.clicked && typeof plan.x === 'number' && typeof plan.y === 'number') {
                        if (!dbg.isAttached()) dbg.attach('1.3');
                        await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mousePressed', x: plan.x, y: plan.y, button: 'left', clickCount: 1 });
                        await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mouseReleased', x: plan.x, y: plan.y, button: 'left', clickCount: 1 });
                        await sleepMs(600);
                        const ack = await win.webContents.executeJavaScript(
                            `QingchiDriver("ack", ${JSON.stringify({ prompt })})`,
                            true
                        ).catch(() => ({ confirmed: false }));
                        if (ack && ack.confirmed) {
                            sentConfirmed = true;
                            break;
                        }
                        continue;
                    }
                    if (currentHost === 'gemini.google.com' && attempt >= 2) {
                        const st = await win.webContents.executeJavaScript(
                            'QingchiDriver("state", {})',
                            true
                        ).catch(() => ({ editor_chars: 0 }));
                        if (st && st.editor_chars > 0) {
                            if (!dbg.isAttached()) dbg.attach('1.3');
                            await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
                            await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
                            await sleepMs(600);
                            const ack = await win.webContents.executeJavaScript(
                                `QingchiDriver("ack", ${JSON.stringify({ prompt })})`,
                                true
                            ).catch(() => ({ confirmed: false }));
                            if (ack && ack.confirmed) {
                                sentConfirmed = true;
                                break;
                            }
                        }
                    }
                    await sleepMs(500);
                }
            } finally {
                if (dbg.isAttached()) dbg.detach();
            }

            if (!sentConfirmed) {
                win.show();
                win.focus();
                this.lastStatus = { open: true, platformId, busy: false, message: '未能自动确认发送，请在弹出窗口核对' };
                return { ok: false, message: '未能自动确认发送，请在弹出窗口检查草稿与登录状态' };
            }

            this.lastStatus = { open: true, platformId, busy: true, message: '已发送提示词，等待回复稳定...' };
            const started = Date.now();
            let lastSignature = '';
            let stableSince = 0;

            while (Date.now() - started < TASK_TIMEOUT_MS) {
                if (!this.win || this.win.isDestroyed()) {
                    throw new Error('AI 协作窗口被提前关闭');
                }
                await sleepMs(POLL_INTERVAL_MS);
                await this._ensureScripts(win, driverSrc, extractorSrc).catch(() => null);
                const extracted = await win.webContents.executeJavaScript(
                    'typeof QingchiCollector !== "undefined" ? QingchiCollector.extract(document, location.hostname) : null',
                    true
                ).catch(() => null);
                if (!extracted || !extracted.text || extracted.task_id !== taskId) continue;
                const sig = `${extracted.task_id}\n${extracted.text}`;
                if (sig !== lastSignature) {
                    lastSignature = sig;
                    stableSince = Date.now();
                    this.lastStatus = {
                        open: true,
                        platformId,
                        busy: true,
                        message: `正在等待回复稳定 (${extracted.text.length} 字符)...`,
                    };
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

/**
 * 统一 AI 网关多平台隔离网页执行器池
 *
 * 为每个平台分配独立 persist session partition、独立 BrowserWindow 与 Write-Ahead Journal，
 * 在发送点击前落盘 sending 状态，崩溃重启后只观测不重发。
 */
class AiGatewayWorkerPool {
    constructor({ getProjectRoot, getApiPort, getUserDataDir }) {
        this.getProjectRoot = getProjectRoot;
        this.getApiPort = getApiPort;
        this.getUserDataDir = getUserDataDir;
        this.workers = new Map();
    }

    _readPageActionsSource() {
        const root = this.getProjectRoot();
        const filePath = path.join(root, 'src', 'resources', 'ai_gateway', 'page_actions.js');
        if (!fs.existsSync(filePath)) {
            throw new Error('未找到统一网关脚本 page_actions.js');
        }
        return fs.readFileSync(filePath, 'utf-8');
    }

    _journalPath(provider) {
        const base = this.getUserDataDir ? this.getUserDataDir() : path.join(this.getProjectRoot(), 'data');
        return path.join(base, 'ai_gateway_journals', provider, 'journal.local.json');
    }

    _readJournal(provider) {
        const target = this._journalPath(provider);
        try {
            if (!fs.existsSync(target)) return null;
            return JSON.parse(fs.readFileSync(target, 'utf-8'));
        } catch (_err) {
            return null;
        }
    }

    _writeJournal(provider, entry) {
        const target = this._journalPath(provider);
        fs.mkdirSync(path.dirname(target), { recursive: true });
        fs.writeFileSync(target, JSON.stringify(entry, null, 2) + '\n', 'utf-8');
    }

    _getOrInitEntry(provider) {
        const spec = GATEWAY_PLATFORMS[provider];
        if (!spec) {
            throw new Error(`不支持的网页执行平台: ${provider}`);
        }
        let entry = this.workers.get(provider);
        if (!entry) {
            entry = {
                provider,
                spec,
                win: null,
                running: false,
                loopPromise: null,
                activeTaskId: '',
                activeClaimToken: '',
                activeApiPort: 0,
                activeToken: '',
                workerId: `electron-${provider}`,
                message: '未启动',
                needsAttention: false,
                updatedAt: new Date().toISOString(),
            };
            this.workers.set(provider, entry);
        }
        return entry;
    }

    _abortActiveTask(entry, reason) {
        const taskId = entry.activeTaskId;
        const claimToken = entry.activeClaimToken;
        const apiPort = entry.activeApiPort;
        const token = entry.activeToken;
        entry.activeTaskId = '';
        entry.activeClaimToken = '';
        entry.activeApiPort = 0;
        entry.activeToken = '';
        if (taskId && claimToken && apiPort) {
            postLocalJson(
                apiPort,
                `/api/ai-gateway/bridge/tasks/${encodeURIComponent(taskId)}/fail`,
                token,
                { worker_id: entry.workerId, claim_token: claimToken, error: reason },
                true
            ).catch(() => null);
        }
    }

    _updateState(entry, patch) {
        Object.assign(entry, patch, { updatedAt: new Date().toISOString() });
    }

    _ensureWindow(entry, visible = false) {
        if (entry.win && !entry.win.isDestroyed()) {
            if (visible && !entry.win.isVisible()) {
                entry.win.show();
                entry.win.focus();
            }
            return entry.win;
        }
        const win = new BrowserWindow({
            width: 1120,
            height: 780,
            show: visible,
            title: `AI 网关执行器 - ${entry.spec.label}`,
            autoHideMenuBar: true,
            webPreferences: {
                partition: `persist:ai-gateway-${entry.provider}`,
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
            entry.win = null;
            entry.running = false;
            this._abortActiveTask(entry, '执行器窗口已关闭，任务中止');
            this._updateState(entry, { activeTaskId: '', message: '窗口已关闭' });
        });
        entry.win = win;
        return win;
    }

    async _fetchToken(apiPort) {
        const resp = await postLocalJson(apiPort, '/api/ai-gateway/bridge/token', '', {}, false);
        if (resp.status >= 200 && resp.status < 300 && resp.data && resp.data.token) {
            return String(resp.data.token);
        }
        throw new Error('无法获取统一 AI 网关配对令牌');
    }

    async _ensurePageActions(win) {
        const loaded = await win.webContents.executeJavaScript(
            'typeof PageActions === "object" && PageActions !== null',
            true
        ).catch(() => false);
        if (!loaded) {
            const src = this._readPageActionsSource();
            await win.webContents.executeJavaScript(`${src}\ntrue;`, true);
        }
    }

    async _ensurePageLoaded(entry, win, forceNavigate = false) {
        const currentUrl = win.webContents.getURL() || '';
        if (forceNavigate || !currentUrl.startsWith('https://') || !currentUrl.includes(entry.spec.host)) {
            await win.loadURL(entry.spec.url);
            await sleepMs(1200);
        }
        await this._ensurePageActions(win);
    }

    async _dispatchCdpAction(win, action) {
        const dbg = win.webContents.debugger;
        try {
            if (!dbg.isAttached()) dbg.attach('1.3');
            if (action.type === 'insertText') {
                await dbg.sendCommand('Input.insertText', { text: String(action.text || '') });
            } else if (action.type === 'click') {
                await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mousePressed', x: action.x, y: action.y, button: 'left', clickCount: 1 });
                await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mouseReleased', x: action.x, y: action.y, button: 'left', clickCount: 1 });
            } else if (action.type === 'enter') {
                await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
                await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
            } else if (action.type === 'backspace') {
                await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 });
                await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 });
            }
        } finally {
            if (dbg.isAttached()) dbg.detach();
        }
    }

    async _heartbeatTask(apiPort, token, entry, taskId, claimToken) {
        await postLocalJson(
            apiPort,
            `/api/ai-gateway/bridge/tasks/${encodeURIComponent(taskId)}/heartbeat`,
            token,
            { worker_id: entry.workerId, claim_token: claimToken },
            true
        ).catch(() => null);
    }

    async _waitGatewayPageReady(entry, win, apiPort, token, taskId, claimToken, ownedPrompts) {
        const host = entry.spec.host;
        const spaDeadline = Date.now() + 25000;
        let lastHb = Date.now();
        let newChatTried = false;
        let waitingForHuman = false;
        let humanDeadline = 0;

        while (entry.running) {
            if (!entry.win || entry.win.isDestroyed()) {
                throw new Error('执行器窗口已关闭');
            }
            if (Date.now() - lastHb >= GATEWAY_HEARTBEAT_MS) {
                lastHb = Date.now();
                await this._heartbeatTask(apiPort, token, entry, taskId, claimToken);
            }
            await this._ensurePageActions(win).catch(() => null);
            const state = await win.webContents.executeJavaScript(
                `PageActions.inspect("", ${JSON.stringify(host)}, true)`,
                true
            ).catch(() => ({ status: 'waiting', error: '等待页面加载' }));

            if (state && state.status === 'ready') {
                return { ready: true };
            }
            if (state && state.code === 'DRAFT_PRESENT' && ownedPrompts.length > 0) {
                const discard = await win.webContents.executeJavaScript(
                    `PageActions.discardOwnedDraft(${JSON.stringify(host)}, ${JSON.stringify(ownedPrompts)})`,
                    true
                ).catch(() => null);
                if (discard && discard.clearDraft) {
                    await this._dispatchCdpAction(win, { type: 'backspace' });
                    await sleepMs(400);
                    continue;
                }
            }
            if (state && state.code === 'CONTEXT_PRESENT' && !newChatTried) {
                newChatTried = true;
                const newChat = await win.webContents.executeJavaScript(
                    `PageActions.newConversation(${JSON.stringify(host)})`,
                    true
                ).catch(() => null);
                if (newChat && newChat.readyToClick) {
                    await this._dispatchCdpAction(win, { type: 'click', x: newChat.x, y: newChat.y });
                    await sleepMs(1200);
                    continue;
                }
            }
            if (state && state.status === 'blocked') {
                if (state.code === 'RATE_LIMIT') {
                    return { ready: false, error: state.error || '官网提示额度或频率限制' };
                }
                if (!waitingForHuman) {
                    waitingForHuman = true;
                    humanDeadline = Date.now() + 90000;
                    win.show();
                    win.focus();
                    this._updateState(entry, {
                        needsAttention: true,
                        message: state.error || '请在弹出窗口完成登录或验证，完成后将自动继续',
                    });
                }
                if (Date.now() >= humanDeadline) {
                    return { ready: false, error: state.error || '等待人工处理登录或验证超时' };
                }
                await sleepMs(2000);
                continue;
            }
            if (!waitingForHuman && Date.now() >= spaDeadline) {
                waitingForHuman = true;
                humanDeadline = Date.now() + 60000;
                win.show();
                win.focus();
                this._updateState(entry, {
                    needsAttention: true,
                    message: (state && state.error) || '网页输入框尚未就绪，请在弹出窗口检查登录状态',
                });
            }
            if (waitingForHuman && Date.now() >= humanDeadline) {
                return { ready: false, error: (state && state.error) || '输入框或页面未就绪' };
            }
            await sleepMs(1200);
        }
        return { ready: false, error: '执行器已停止' };
    }

    async _executeTask(entry, apiPort, token, task) {
        const taskId = String(task.id || '');
        const claimToken = String(task.claim_token || '');
        const prompt = String(task.prompt || '');
        const { marker, wirePrompt } = buildWirePrompt(taskId, prompt);
        const host = entry.spec.host;
        const win = this._ensureWindow(entry, false);

        entry.activeClaimToken = claimToken;
        entry.activeApiPort = apiPort;
        entry.activeToken = token;
        this._updateState(entry, { activeTaskId: taskId, needsAttention: false, message: '正在准备目标网页' });
        const prevJournal = this._readJournal(entry.provider);
        const alreadySending = Boolean(
            prevJournal && prevJournal.taskId === taskId && prevJournal.phase === 'sending'
        );

        try {
            await this._ensurePageLoaded(entry, win, !alreadySending);

            if (!alreadySending) {
                const ownedPrompts = prevJournal && prevJournal.wirePrompt && prevJournal.phase === 'done'
                    ? [prevJournal.wirePrompt]
                    : (prevJournal && prevJournal.prompt && prevJournal.phase === 'done' ? [prevJournal.prompt] : []);
                const readyRes = await this._waitGatewayPageReady(entry, win, apiPort, token, taskId, claimToken, ownedPrompts);
                if (!readyRes.ready) {
                    const reason = readyRes.error || '需要人工处理登录或验证';
                    this._updateState(entry, { needsAttention: true, message: reason });
                    await postLocalJson(
                        apiPort,
                        `/api/ai-gateway/bridge/tasks/${encodeURIComponent(taskId)}/fail`,
                        token,
                        { worker_id: entry.workerId, claim_token: claimToken, error: reason },
                        true
                    );
                    return;
                }

                if (host === 'chat.deepseek.com') {
                    await win.webContents.executeJavaScript(
                        `PageActions.selectReasoning(${JSON.stringify(host)})`,
                        true
                    ).catch(() => null);
                }

                let sent = false;
                let lastReason = '输入框或发送按钮未就绪';
                for (let attempt = 0; attempt < 6; attempt += 1) {
                    await this._ensurePageActions(win).catch(() => null);
                    const plan = await win.webContents.executeJavaScript(
                        `PageActions.prepare(${JSON.stringify(wirePrompt)}, ${JSON.stringify(host)})`,
                        true
                    ).catch((err) => ({ error: err && err.message ? err.message : '页面准备失败' }));
                    if (plan && plan.needsInput) {
                        await this._dispatchCdpAction(win, { type: 'insertText', text: wirePrompt });
                        await sleepMs(500);
                        continue;
                    }
                    if (plan && plan.code === 'PROMPT_TOO_LONG') {
                        lastReason = plan.error;
                        break;
                    }
                    if (plan && plan.readyToClick) {
                        // 发送前先落盘 Write-Ahead Journal，崩溃重启后只观测不重发
                        this._writeJournal(entry.provider, {
                            taskId,
                            claimToken,
                            prompt,
                            wirePrompt,
                            marker,
                            phase: 'sending',
                            startedAt: new Date().toISOString(),
                        });
                        if (plan.submitKey === 'Enter') {
                            await this._dispatchCdpAction(win, { type: 'enter' });
                        } else {
                            await this._dispatchCdpAction(win, { type: 'click', x: plan.x, y: plan.y });
                        }
                        this._writeJournal(entry.provider, {
                            taskId,
                            claimToken,
                            prompt,
                            wirePrompt,
                            marker,
                            phase: 'waiting',
                            startedAt: new Date().toISOString(),
                        });
                        sent = true;
                        break;
                    }
                    if (plan && plan.error) lastReason = plan.error;
                    if (plan && plan.waiting) {
                        await sleepMs(500);
                        continue;
                    }
                    await sleepMs(500);
                }
                if (!sent) {
                    this._updateState(entry, { needsAttention: true, message: lastReason });
                    await postLocalJson(
                        apiPort,
                        `/api/ai-gateway/bridge/tasks/${encodeURIComponent(taskId)}/fail`,
                        token,
                        { worker_id: entry.workerId, claim_token: claimToken, error: lastReason },
                        true
                    );
                    return;
                }
            } else {
                this._updateState(entry, { message: '检测到未完结发送记录，进入只读观测模式' });
            }

            const started = Date.now();
            let lastHeartbeat = 0;
            let lastAnswer = '';
            let stableSince = 0;
            const timeoutMs = Math.min(Math.max(Number(task.timeout_seconds || 180) * 1000, 30000), 10 * 60 * 1000);

            while (entry.running && Date.now() - started < timeoutMs) {
                if (!entry.win || entry.win.isDestroyed()) {
                    throw new Error('执行器窗口已关闭');
                }
                if (Date.now() - lastHeartbeat >= GATEWAY_HEARTBEAT_MS) {
                    lastHeartbeat = Date.now();
                    await this._heartbeatTask(apiPort, token, entry, taskId, claimToken);
                }
                await sleepMs(POLL_INTERVAL_MS);
                await this._ensurePageActions(win).catch(() => null);
                const inspected = await win.webContents.executeJavaScript(
                    `PageActions.inspect(${JSON.stringify(marker)}, ${JSON.stringify(host)}, false)`,
                    true
                ).catch(() => null);
                if (!inspected) continue;
                if (inspected.status === 'blocked') {
                    win.show();
                    win.focus();
                    this._updateState(entry, { needsAttention: true, message: inspected.error || '等待人工处理' });
                    continue;
                }
                if (inspected.status === 'answer' && inspected.text) {
                    const text = String(inspected.text);
                    if (text !== lastAnswer) {
                        lastAnswer = text;
                        stableSince = Date.now();
                        this._updateState(entry, { message: `正在稳定采样回复 (${text.length} 字符)` });
                        continue;
                    }
                    if (Date.now() - stableSince >= GATEWAY_STABLE_MS) {
                        const comp = await postLocalJson(
                            apiPort,
                            `/api/ai-gateway/bridge/tasks/${encodeURIComponent(taskId)}/complete`,
                            token,
                            { worker_id: entry.workerId, claim_token: claimToken, result: text },
                            true
                        );
                        this._writeJournal(entry.provider, {
                            taskId,
                            claimToken,
                            prompt,
                            wirePrompt,
                            marker,
                            phase: 'done',
                            completedAt: new Date().toISOString(),
                        });
                        this._updateState(entry, {
                            activeTaskId: '',
                            message: comp.status >= 200 && comp.status < 300 ? '已完成最近任务回传' : '回传冲突或租约过期',
                        });
                        return;
                    }
                }
            }
            this._updateState(entry, { activeTaskId: '', message: '等待回复超时，已保留发送记录待核对' });
        } finally {
            entry.activeTaskId = '';
            entry.activeClaimToken = '';
            entry.activeApiPort = 0;
            entry.activeToken = '';
        }
    }

    async _runLoop(entry) {
        while (entry.running) {
            try {
                const apiPort = this.getApiPort();
                if (!apiPort) {
                    this._updateState(entry, { message: '等待本地服务端口就绪' });
                    await sleepMs(GATEWAY_IDLE_POLL_MS);
                    continue;
                }
                const token = await this._fetchToken(apiPort);
                const claim = await postLocalJson(
                    apiPort,
                    '/api/ai-gateway/bridge/claim',
                    token,
                    { provider: entry.provider, worker_id: entry.workerId },
                    true
                );
                const task = claim.status >= 200 && claim.status < 300 && claim.data ? claim.data.task : null;
                if (!task) {
                    if (!entry.needsAttention) {
                        this._updateState(entry, { activeTaskId: '', message: '运行中，待领取任务' });
                    }
                    await sleepMs(GATEWAY_IDLE_POLL_MS);
                    continue;
                }
                await this._executeTask(entry, apiPort, token, task);
            } catch (err) {
                this._updateState(entry, {
                    activeTaskId: '',
                    message: `执行异常: ${err && err.message ? err.message : String(err)}`,
                });
                await sleepMs(GATEWAY_IDLE_POLL_MS);
            }
        }
        this._updateState(entry, { activeTaskId: '', message: entry.needsAttention ? entry.message : '已停止' });
    }

    async openLogin(provider) {
        const entry = this._getOrInitEntry(provider);
        const win = this._ensureWindow(entry, true);
        await win.loadURL(entry.spec.url);
        this._updateState(entry, { needsAttention: false, message: '已打开登录窗口' });
        return { ok: true, status: this.getStatus() };
    }

    async startWorker(provider) {
        const entry = this._getOrInitEntry(provider);
        if (entry.running) {
            return { ok: true, status: this.getStatus() };
        }
        entry.running = true;
        this._updateState(entry, { needsAttention: false, message: '正在启动执行器' });
        entry.loopPromise = this._runLoop(entry);
        return { ok: true, status: this.getStatus() };
    }

    stopWorker(provider) {
        const entry = this.workers.get(provider);
        if (!entry) return { ok: true, status: this.getStatus() };
        entry.running = false;
        this._abortActiveTask(entry, '执行器已手动停止，任务中止');
        this._updateState(entry, { activeTaskId: '', message: '正在停止' });
        return { ok: true, status: this.getStatus() };
    }

    getStatus() {
        const items = Object.keys(GATEWAY_PLATFORMS).map((id) => {
            const spec = GATEWAY_PLATFORMS[id];
            const entry = this.workers.get(id);
            return {
                provider: id,
                label: spec.label,
                url: spec.url,
                running: Boolean(entry && entry.running),
                windowOpen: Boolean(entry && entry.win && !entry.win.isDestroyed()),
                activeTaskId: entry ? entry.activeTaskId : '',
                needsAttention: Boolean(entry && entry.needsAttention),
                message: entry ? entry.message : '未启动',
                updatedAt: entry ? entry.updatedAt : '',
            };
        });
        return { ok: true, workers: items };
    }

    close() {
        for (const entry of this.workers.values()) {
            entry.running = false;
            if (entry.win && !entry.win.isDestroyed()) {
                entry.win.close();
            }
            entry.win = null;
        }
        return { ok: true };
    }
}

function registerAiHelperIpc(ipcMain, { getProjectRoot, getApiPort, getUserDataDir, validateSender }) {
    const manager = new AiHelperWindowManager({ getProjectRoot, getApiPort });
    const gatewayPool = new AiGatewayWorkerPool({ getProjectRoot, getApiPort, getUserDataDir });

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

    ipcMain.handle('aiGateway:openLogin', async (event, payload) => {
        if (!validateSender(event.senderFrame)) return { ok: false, message: '未授权的调用来源' };
        return gatewayPool.openLogin(String((payload && payload.provider) || ''));
    });

    ipcMain.handle('aiGateway:startWorker', async (event, payload) => {
        if (!validateSender(event.senderFrame)) return { ok: false, message: '未授权的调用来源' };
        return gatewayPool.startWorker(String((payload && payload.provider) || ''));
    });

    ipcMain.handle('aiGateway:stopWorker', (event, payload) => {
        if (!validateSender(event.senderFrame)) return { ok: false, message: '未授权的调用来源' };
        return gatewayPool.stopWorker(String((payload && payload.provider) || ''));
    });

    ipcMain.handle('aiGateway:status', (event) => {
        if (!validateSender(event.senderFrame)) return { ok: false, workers: [] };
        return gatewayPool.getStatus();
    });

    return {
        close: () => {
            manager.close();
            gatewayPool.close();
        },
        manager,
        gatewayPool,
    };
}

module.exports = {
    AiHelperWindowManager,
    AiGatewayWorkerPool,
    registerAiHelperIpc,
    GATEWAY_PLATFORMS,
    extractMarker,
    buildWirePrompt,
    resolvePlatformPartition,
};
