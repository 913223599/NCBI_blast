/**
 * NCBI Bio-Station — Electron Main Process
 * 
 * 职责：
 * 1. 管理 BrowserWindow 生命周期
 * 2. 启动/监控/停止 Python Sidecar (FastAPI)
 * 3. 提供 IPC 端点：文件对话框、外部链接、系统集成
 */

const { app, BrowserWindow, ipcMain, dialog, shell } = require('electron');
const { spawn, execFile, execFileSync } = require('child_process');
const path = require('path');
const http = require('http');
const fs = require('fs');
const {
    normalizeResolvedPath,
    isSensitiveFile,
    isAllowedExternalUrl,
    isSafeReadPath: checkSafeReadPath,
    isSafeWritePath: checkSafeWritePath,
    classifyOpenPathAction,
    resolveMainLogFile,
} = require('./security_utils');
const { registerAiHelperIpc } = require('./ai_helper_window');

// ─── 启动日志落盘（开发态写 electron-shell/dev.log，打包态写用户可写日志目录） ───
// Windows 下 electron.exe 是 GUI 子系统进程，快速退出或崩溃时控制台输出容易丢失，
// 因此主进程日志同时写入文件，且打包态必须避开只读 app.asar。
function initMainLogFile() {
    const isPackaged = Boolean(app && app.isPackaged);
    let logsDir = '';
    let userDataDir = '';
    if (isPackaged && app && typeof app.getPath === 'function') {
        try { logsDir = app.getPath('logs') || ''; } catch { logsDir = ''; }
        try { userDataDir = app.getPath('userData') || ''; } catch { userDataDir = ''; }
    }
    const target = resolveMainLogFile({ isPackaged, dirName: __dirname, logsDir, userDataDir });
    try {
        fs.mkdirSync(path.dirname(target), { recursive: true });
    } catch (err) {
        process.stderr.write(`[Electron] 创建日志目录失败: ${err && err.message ? err.message : err}\n`);
    }
    return target;
}

const LOG_FILE = initMainLogFile();
const LOG_MAX_BYTES = 2 * 1024 * 1024;

function rotateLogIfNeeded() {
    try {
        if (fs.existsSync(LOG_FILE) && fs.statSync(LOG_FILE).size > LOG_MAX_BYTES) {
            fs.renameSync(LOG_FILE, `${LOG_FILE}.old`);
        }
    } catch (err) {
        process.stderr.write(`[Electron] 日志轮转失败: ${err && err.message ? err.message : err}\n`);
    }
}

function writeLogLine(level, args) {
    const text = args.map((arg) => {
        if (typeof arg === 'string') return arg;
        if (arg instanceof Error) return arg.stack || arg.message;
        try { return JSON.stringify(arg); } catch (_err) { return String(arg); }
    }).join(' ');
    try {
        fs.appendFileSync(LOG_FILE, `[${new Date().toISOString()}] [${level}] ${text}\r\n`);
    } catch (err) {
        process.stderr.write(`[Electron] 写入 dev.log 失败: ${err && err.message ? err.message : err}\n`);
    }
}

rotateLogIfNeeded();
for (const [level, method] of [['INFO', 'log'], ['WARN', 'warn'], ['ERROR', 'error']]) {
    const original = console[method].bind(console);
    console[method] = (...args) => {
        original(...args);
        writeLogLine(level, args);
    };
}

function resolveProjectRoot() {
    const devRoot = path.resolve(__dirname, '..');
    if (app && app.isPackaged && process.resourcesPath) {
        return process.resourcesPath;
    }
    return devRoot;
}

const PROJECT_ROOT = resolveProjectRoot();

/**
 * 安装包/便携版把后端放在 resources（便携版还是临时解压目录），
 * 数据库必须写到稳定的用户数据目录，否则重启后读数会丢。
 */
function resolveDataDir() {
    const envDir = (process.env.BIOSTATION_DATA_DIR || process.env.NCBI_DATA_DIR || '').trim();
    if (envDir) return envDir;
    if (app && app.isPackaged && typeof app.getPath === 'function') {
        const dir = path.join(app.getPath('userData'), 'data');
        try {
            fs.mkdirSync(dir, { recursive: true });
        } catch (err) {
            console.warn(`[Electron] 创建用户数据目录失败: ${err && err.message ? err.message : err}`);
        }
        return dir;
    }
    return '';
}

const DATA_DIR = resolveDataDir();

function loadAppMetadata() {
    const runtimeVersion =
        app && typeof app.getVersion === 'function' ? app.getVersion() : '';
    const fallback = {
        name: 'NCBI Bio-Station',
        version: runtimeVersion || '0.0.0-dev',
    };
    const candidates = [path.join(PROJECT_ROOT, 'version.json')];
    if (process.resourcesPath) {
        candidates.push(path.join(process.resourcesPath, 'version.json'));
    }
    for (const versionPath of candidates) {
        try {
            if (!fs.existsSync(versionPath)) continue;
            const parsed = JSON.parse(fs.readFileSync(versionPath, 'utf-8'));
            return {
                name: typeof parsed.name === 'string' && parsed.name.trim() ? parsed.name.trim() : fallback.name,
                version: typeof parsed.version === 'string' && parsed.version.trim() ? parsed.version.trim() : fallback.version,
            };
        } catch (err) {
            console.warn('[Electron] 读取 version.json 失败，尝试下一个候选或回退:', err && err.message ? err.message : err);
        }
    }
    return fallback;
}

const APP_META = loadAppMetadata();

console.log('=======================================');
console.log(`  ${APP_META.name} v${APP_META.version} — Electron Shell`);
console.log(`  启动于 ${new Date().toLocaleString()}`);
console.log('=======================================');

// ─── 环境自检：ELECTRON_RUN_AS_NODE 会让 electron.exe 退化为纯 Node ───
// 该变量被上层宿主进程注入时，app 为 undefined，此处会立刻抛错并静默退出。
if (!app || typeof app.whenReady !== 'function') {
    console.error('[Electron] 当前进程不具备 Electron 主进程 API (app 未定义)。');
    console.error('[Electron] 常见原因: 环境变量 ELECTRON_RUN_AS_NODE=1 使 electron.exe 以纯 Node 模式运行。');
    console.error('[Electron] 处理办法: 清除该环境变量后重启 (RUN_DEV_ELECTRON.bat 会自动清理)。');
    process.exit(1);
}

// ─── 屏蔽 Chromium 内部噪音 ──────────────────────────
app.commandLine.appendSwitch('disable-features', 'AutofillServerCommunication,AutofillEnableAccountWalletStorage');
app.commandLine.appendSwitch('log-level', '3');
// 注意: 不要启用 'remote-debugging-pipe'。该开关要求由外部控制端提供 fd3/fd4 管道，
// 独立运行时会干扰调试端点初始化 (见 electron/electron#27287)，仅自动化测试时才需要。

// ─── 远程桌面 / 老旧核显兼容性渲染开关（按需通过环境变量开启，不影响默认硬件加速） ─
if (process.env.BIOSTATION_SOFTWARE_WEBGL === '1') {
    app.commandLine.appendSwitch('use-gl', 'angle');
    app.commandLine.appendSwitch('use-angle', 'swiftshader');
    app.commandLine.appendSwitch('enable-unsafe-swiftshader');
    console.log('[Electron] 已通过 BIOSTATION_SOFTWARE_WEBGL=1 启用 SwiftShader 软件 WebGL 渲染');
} else if (process.env.BIOSTATION_DISABLE_GPU === '1') {
    app.disableHardwareAcceleration();
    console.log('[Electron] 已通过 BIOSTATION_DISABLE_GPU=1 禁用 GPU 硬件加速');
}

// ─── 配置常量与跨平台路径解析 ──────────────────────
const API_SERVER_SCRIPT = path.join(PROJECT_ROOT, 'src', 'backend', 'api_server.py');
const API_PORT = 8765;
const VITE_PORT = 5173;
const IS_DEV = process.argv.includes('--dev');
const PYTHON_STDERR_TAIL_LIMIT = 30;

function isWindowsStoreAlias(exePath) {
    if (process.platform !== 'win32' || typeof exePath !== 'string') return false;
    return exePath.toLowerCase().includes(`${path.sep}microsoft${path.sep}windowsapps${path.sep}`);
}

function findSystemPythonInPath() {
    const rawPath = process.env.PATH || '';
    const dirs = rawPath.split(path.delimiter).map((d) => d.trim()).filter(Boolean);
    const exeNames = process.platform === 'win32'
        ? ['python.exe', 'python3.exe']
        : ['python3', 'python'];
    for (const dir of dirs) {
        if (process.platform === 'win32' && dir.toLowerCase().includes('microsoft\\windowsapps')) {
            continue;
        }
        for (const exeName of exeNames) {
            const candidate = path.join(dir, exeName);
            if (fs.existsSync(candidate) && !isWindowsStoreAlias(candidate)) {
                return candidate;
            }
        }
    }
    return null;
}

function resolvePythonExecutable() {
    const devRoot = path.resolve(__dirname, '..');
    const candidates = [];
    const envPython = (process.env.BIOSTATION_PYTHON_EXE || '').trim();
    if (envPython) {
        candidates.push(envPython);
    }

    const roots = Array.from(new Set([PROJECT_ROOT, devRoot].filter(Boolean)));
    for (const rootDir of roots) {
        if (process.platform === 'win32') {
            candidates.push(path.join(rootDir, '.venv', 'Scripts', 'python.exe'));
            candidates.push(path.join(rootDir, 'tools', 'runtime', 'python', 'python.exe'));
        } else {
            candidates.push(path.join(rootDir, '.venv', 'bin', 'python'));
            candidates.push(path.join(rootDir, '.venv', 'bin', 'python3'));
            candidates.push(path.join(rootDir, 'tools', 'runtime', 'python', 'bin', 'python3'));
            candidates.push(path.join(rootDir, 'tools', 'runtime', 'python', 'bin', 'python'));
        }
    }

    if (process.resourcesPath) {
        if (process.platform === 'win32') {
            candidates.push(path.join(process.resourcesPath, 'python', 'python.exe'));
            candidates.push(path.join(process.resourcesPath, '.venv', 'Scripts', 'python.exe'));
        } else {
            candidates.push(path.join(process.resourcesPath, 'python', 'bin', 'python3'));
            candidates.push(path.join(process.resourcesPath, 'python', 'bin', 'python'));
            candidates.push(path.join(process.resourcesPath, '.venv', 'bin', 'python'));
        }
    }

    for (const candidate of candidates) {
        if (candidate && fs.existsSync(candidate) && !isWindowsStoreAlias(candidate)) {
            return candidate;
        }
    }
    return findSystemPythonInPath();
}

function resolvePreflightScript() {
    const devRoot = path.resolve(__dirname, '..');
    const roots = Array.from(new Set([PROJECT_ROOT, devRoot, process.resourcesPath].filter(Boolean)));
    for (const rootDir of roots) {
        const primary = path.join(rootDir, 'src', 'utils', 'verify_and_install_deps.py');
        if (fs.existsSync(primary)) return primary;
        const legacy = path.join(rootDir, 'scripts', 'verify_and_install_deps.py');
        if (fs.existsSync(legacy)) return legacy;
    }
    return null;
}

function resolveSidecarTarget() {
    const sidecarBin = (process.env.BIOSTATION_SIDECAR_BIN || '').trim();
    if (sidecarBin && !sidecarBin.toLowerCase().endsWith('.py') && fs.existsSync(sidecarBin)) {
        return {
            mode: 'binary',
            executable: sidecarBin,
            scriptPath: null,
            preflightScript: null,
        };
    }
    return {
        mode: 'python',
        executable: resolvePythonExecutable(),
        scriptPath: API_SERVER_SCRIPT,
        preflightScript: resolvePreflightScript(),
    };
}

function resolveFrontendHtmlPath() {
    if (process.resourcesPath) {
        const packedDist = path.join(process.resourcesPath, 'web-next-dist', 'index.html');
        if (fs.existsSync(packedDist)) return packedDist;
    }
    return path.join(PROJECT_ROOT, 'src', 'web-next', 'dist', 'index.html');
}

// ─── 状态变量 ─────────────────────────────────────
let pythonProcess = null;
let mainWindow = null;
let isQuitting = false;
let forceQuit = false;
let closeConfirmPending = false;
let closeConfirmFallbackTimer = null;
let nativeCloseDialogActive = false;
let preflightWarnings = [];
let pythonStderrTail = [];
let tencentDocsAuthCleared = false;

function clearCloseConfirmTimer() {
    if (closeConfirmFallbackTimer) {
        clearTimeout(closeConfirmFallbackTimer);
        closeConfirmFallbackTimer = null;
    }
}

function clearTencentDocsAuthOnExit() {
    if (tencentDocsAuthCleared) return;
    tencentDocsAuthCleared = true;
    const devRoot = path.resolve(__dirname, '..');
    const roots = Array.from(new Set([DATA_DIR, PROJECT_ROOT, devRoot].filter(Boolean)));
    const fileRelTargets = [
        ['export_cache.xlsx'],
        ['export_cache_meta.json'],
        ['Default', 'Cookies'],
        ['Default', 'Cookies-journal'],
        ['Default', 'Network', 'Cookies'],
        ['Default', 'Network', 'Cookies-journal'],
    ];
    const dirRelTargets = [
        ['Default', 'Session Storage'],
        ['Default', 'Local Storage'],
        ['Default', 'IndexedDB'],
        ['Default', 'WebStorage'],
    ];

    for (const rootDir of roots) {
        const profilesRoot = path.join(rootDir, 'storage', 'biobank', 'browser_profiles', 'tencent_docs');
        if (!fs.existsSync(profilesRoot)) continue;
        let entries = [];
        try {
            entries = fs.readdirSync(profilesRoot, { withFileTypes: true });
        } catch (err) {
            console.warn('[Electron] 扫描腾讯文档登录配置目录失败:', err && err.message ? err.message : err);
            continue;
        }

        for (const entry of entries) {
            if (!entry.isDirectory() || !/^[A-Za-z0-9_-]{1,40}$/.test(entry.name)) continue;
            const profileDir = path.join(profilesRoot, entry.name);
            for (const relParts of fileRelTargets) {
                const target = path.join(profileDir, ...relParts);
                try {
                    if (fs.existsSync(target)) fs.unlinkSync(target);
                } catch (err) {
                    console.warn(`[Electron] 清理登录缓存文件失败 (${target}):`, err && err.message ? err.message : err);
                }
            }
            for (const relParts of dirRelTargets) {
                const target = path.join(profileDir, ...relParts);
                try {
                    if (fs.existsSync(target)) fs.rmSync(target, { recursive: true, force: true });
                } catch (err) {
                    console.warn(`[Electron] 清理登录缓存目录失败 (${target}):`, err && err.message ? err.message : err);
                }
            }
            const stateFile = path.join(profileDir, 'session_state.json');
            const resetState = {
                logged_in: false,
                expired: false,
                profile_name: entry.name,
                profile_dir: profileDir,
                last_login_at: null,
                login_ts: null,
                expires_at: null,
                remaining_sec: 0,
                ttl_sec: 28800,
                last_url: '',
                cleared_reason: 'electron_exit',
                cleared_at: new Date().toISOString(),
                message: '软件退出已自动清理登录记录，请重新点击【打开浏览器扫码登录】。',
            };
            try {
                fs.writeFileSync(stateFile, JSON.stringify(resetState, null, 2), 'utf-8');
            } catch (err) {
                console.warn(`[Electron] 重置会话状态失败 (${stateFile}):`, err && err.message ? err.message : err);
            }
        }
    }
}

function finalizeAppClose() {
    clearCloseConfirmTimer();
    closeConfirmPending = false;
    forceQuit = true;
    isQuitting = true;
    clearTencentDocsAuthOnExit();
    stopPythonSidecar();
    if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.close();
    }
    app.quit();
}

async function showNativeCloseConfirmDialog(targetWindow) {
    if (forceQuit || nativeCloseDialogActive) return;
    nativeCloseDialogActive = true;
    try {
        const dialogOptions = {
            type: 'question',
            title: '确认退出',
            message: '确定要关闭 NCBI Bio-Station 吗？',
            detail: '关闭软件将中止后台计算服务并自动清理在线文档登录记录。',
            buttons: ['取消', '确认退出'],
            defaultId: 0,
            cancelId: 0,
            noLink: true,
        };
        const result = targetWindow && !targetWindow.isDestroyed()
            ? await dialog.showMessageBox(targetWindow, dialogOptions)
            : await dialog.showMessageBox(dialogOptions);
        if (result && result.response === 1) {
            finalizeAppClose();
        } else {
            closeConfirmPending = false;
        }
    } catch (err) {
        console.error('[Electron] 弹出原生退出确认框异常:', err && err.message ? err.message : err);
        closeConfirmPending = false;
    } finally {
        nativeCloseDialogActive = false;
    }
}

// IPC 安全校验与路径授权白名单
const ALLOWED_DEV_ORIGINS = new Set([
    `http://localhost:${VITE_PORT}`,
    `http://127.0.0.1:${VITE_PORT}`,
    `http://localhost:${API_PORT}`,
    `http://127.0.0.1:${API_PORT}`,
]);
const ALLOWED_PROD_ORIGINS = new Set([
    `http://localhost:${API_PORT}`,
    `http://127.0.0.1:${API_PORT}`,
]);
const approvedReadPaths = new Set();
const approvedWritePaths = new Set();
const MAX_BINARY_WRITE_BYTES = 100 * 1024 * 1024;

function validateSender(frame) {
    if (!frame) return false;
    const origin = frame.origin || '';
    if (IS_DEV ? ALLOWED_DEV_ORIGINS.has(origin) : ALLOWED_PROD_ORIGINS.has(origin)) return true;
    const url = frame.url || '';
    if (!IS_DEV && url.startsWith('file://')) {
        const normalizedUrl = decodeURIComponent(url).replace(/\\/g, '/').toLowerCase();
        const distRoots = [path.join(PROJECT_ROOT, 'src', 'web-next', 'dist')];
        if (process.resourcesPath) {
            distRoots.push(path.join(process.resourcesPath, 'web-next-dist'));
        }
        for (const rootDir of distRoots) {
            const rawPrefix = `file:///${rootDir.replace(/\\/g, '/').toLowerCase()}`;
            const expectedPrefix = rawPrefix.endsWith('/') ? rawPrefix : `${rawPrefix}/`;
            if (normalizedUrl.startsWith(expectedPrefix)) return true;
        }
    }
    console.warn(`[Electron:Security] 拦截未授权 IPC 来源: origin=${origin}, url=${url}`);
    return false;
}

function isSafeReadPath(targetPath) {
    return checkSafeReadPath(targetPath, {
        projectRoot: PROJECT_ROOT,
        dataDir: DATA_DIR,
        approvedReadPaths,
    });
}

function isSafeWritePath(targetPath) {
    return checkSafeWritePath(targetPath, {
        projectRoot: PROJECT_ROOT,
        dataDir: DATA_DIR,
        approvedWritePaths,
    });
}

// ─── Python Sidecar 管理 ──────────────────────────

function killPortProcess(port) {
    if (process.platform === 'win32') {
        try {
            const { execFileSync } = require('child_process');
            const psScript = `$c = @(Get-NetTCPConnection -LocalPort ${port} -State Listen -ErrorAction SilentlyContinue); if ($c.Count -gt 0) { $c | Select-Object -ExpandProperty OwningProcess -Unique }; exit 0`;
            const out = execFileSync(
                'powershell',
                ['-NoProfile', '-Command', psScript],
                { windowsHide: true, encoding: 'utf-8' }
            ).trim();
            if (out) {
                const pids = [...new Set(out.split(/\r?\n/).map(p => p.trim()).filter(Boolean))];
                for (const pid of pids) {
                    if (pid && pid !== '0' && pid !== String(process.pid)) {
                        console.log(`[Electron] 检测到残留孤儿进程 PID ${pid} 占用端口 ${port}，正在执行端口清理自愈...`);
                        try {
                            execFileSync('taskkill', ['/F', '/PID', pid], { stdio: 'ignore', windowsHide: true });
                            console.log(`[Electron] 成功释放端口 ${port} (已终止进程 PID ${pid})`);
                        } catch (err) {
                            console.warn(`[Electron] 清理端口 ${port} 进程 PID ${pid} 失败:`, err && err.message ? err.message : err);
                        }
                    }
                }
            }
        } catch (e) {
            console.warn('[Electron] 检查端口占用提示:', e.message);
        }
    }
}

function formatExitCode(code) {
    if (typeof code !== 'number' || !Number.isFinite(code)) {
        return String(code);
    }
    const hex = (code >>> 0).toString(16).toUpperCase().padStart(8, '0');
    return `${code} (0x${hex})`;
}

function pushPythonStderrTail(line) {
    if (!line) return;
    pythonStderrTail.push(line);
    if (pythonStderrTail.length > PYTHON_STDERR_TAIL_LIMIT) {
        pythonStderrTail.shift();
    }
}

function runPythonPreflight(pythonExe, preflightScript) {
    return new Promise((resolve) => {
        if (!pythonExe || !fs.existsSync(pythonExe)) {
            resolve({
                ok: false,
                missingCore: [],
                missingFeature: [],
                pythonExecutable: pythonExe || '',
                installCommand: 'python -m pip install -r requirements.txt',
                repairCommand: 'python src/utils/verify_and_install_deps.py',
                rawError: pythonExe
                    ? `未找到指定的 Python 解释器: ${pythonExe}`
                    : '未找到可用的 Python 解释器（请检查 .venv、tools/runtime/python 或系统 PATH）。',
            });
            return;
        }
        if (!preflightScript || !fs.existsSync(preflightScript)) {
            resolve({
                ok: true,
                skipped: true,
                missingCore: [],
                missingFeature: [],
                pythonExecutable: pythonExe,
                installCommand: `"${pythonExe}" -m pip install -r requirements.txt`,
                repairCommand: `"${pythonExe}" src/utils/verify_and_install_deps.py`,
                rawError: '未找到预检脚本，已跳过预检。',
            });
            return;
        }

        execFile(
            pythonExe,
            ['-X', 'utf8', preflightScript, '--preflight-json'],
            {
                cwd: PROJECT_ROOT,
                timeout: 5000,
                windowsHide: true,
                env: {
                    ...process.env,
                    PYTHONPATH: PROJECT_ROOT,
                    PYTHONUTF8: '1',
                    PYTHONIOENCODING: 'utf-8',
                },
            },
            (err, stdout, stderr) => {
                const lines = String(stdout || '')
                    .split(/\r?\n/)
                    .map((line) => line.trim())
                    .filter(Boolean);
                const lastLine = lines.length > 0 ? lines[lines.length - 1] : '';
                if (lastLine) {
                    try {
                        const parsed = JSON.parse(lastLine);
                        resolve({
                            ok: Boolean(parsed.ok),
                            missingCore: Array.isArray(parsed.missing_core) ? parsed.missing_core : [],
                            missingFeature: Array.isArray(parsed.missing_feature) ? parsed.missing_feature : [],
                            pythonExecutable: String(parsed.python_executable || pythonExe),
                            installCommand: String(
                                parsed.install_command || `"${pythonExe}" -m pip install -r requirements.txt`
                            ),
                            repairCommand: String(
                                parsed.repair_command || `"${pythonExe}" src/utils/verify_and_install_deps.py`
                            ),
                            rawError: '',
                        });
                        return;
                    } catch (parseErr) {
                        console.warn(
                            '[Electron:WARN] 解析 Python 预检 JSON 失败:',
                            parseErr && parseErr.message ? parseErr.message : parseErr
                        );
                    }
                }
                const errDetail = (stderr && String(stderr).trim()) || (err && err.message) || '未知预检异常';
                resolve({
                    ok: false,
                    missingCore: [],
                    missingFeature: [],
                    pythonExecutable: pythonExe,
                    installCommand: `"${pythonExe}" -m pip install -r requirements.txt`,
                    repairCommand: `"${pythonExe}" src/utils/verify_and_install_deps.py`,
                    rawError: errDetail,
                });
            }
        );
    });
}

function startPythonSidecar(sidecarTarget) {
    killPortProcess(API_PORT);
    pythonStderrTail = [];
    const target = sidecarTarget || resolveSidecarTarget();
    const isBinaryMode = target.mode === 'binary';
    const args = isBinaryMode ? [] : ['-m', 'src.backend.api_server'];

    console.log('[Electron] 启动 Python Sidecar...');
    console.log(`[Electron] 模式: ${target.mode}`);
    console.log(`[Electron] 可执行文件: ${target.executable}`);
    if (target.scriptPath) {
        console.log(`[Electron] Script: ${target.scriptPath}`);
    }

    const proc = spawn(target.executable, args, {
        cwd: PROJECT_ROOT,
        windowsHide: true,
        env: {
            ...process.env,
            PYTHONPATH: PROJECT_ROOT,
            PYTHONUTF8: '1',
            PYTHONIOENCODING: 'utf-8',
            PYTHONLEGACYWINDOWSSTDIO: 'utf-8',
            PATH: process.env.PATH,
            ...(DATA_DIR ? { BIOSTATION_DATA_DIR: DATA_DIR } : {}),
            ...(process.resourcesPath ? { BIOSTATION_RESOURCES_DIR: process.resourcesPath } : {}),
        },
        stdio: ['pipe', 'pipe', 'pipe'],
    });

    proc.stdout.on('data', (data) => {
        const msg = data.toString().trim();
        if (msg) console.log(`[Python] ${msg}`);
    });

    proc.stderr.on('data', (data) => {
        const lines = data.toString().split(/\r?\n/);
        for (const rawLine of lines) {
            const line = rawLine.trim();
            if (!line) continue;
            pushPythonStderrTail(line);
            if (/^INFO:\s/.test(line)) {
                console.log(`[Python] ${line}`);
            } else {
                console.log(`[Python:ERR] ${line}`);
            }
        }
    });

    proc.on('exit', (code) => {
        console.log(`[Electron] Python Sidecar 退出，退出码: ${code}`);
        if (pythonProcess === proc) {
            pythonProcess = null;
        }
    });

    proc.on('error', (err) => {
        console.error('[Electron] Python Sidecar 启动失败:', err);
    });

    return proc;
}

function waitForPythonReady(proc, maxRetries = 60, intervalMs = 500) {
    return new Promise((resolve) => {
        let attempt = 0;
        let isResolved = false;
        let retryTimer = null;

        const finish = (result) => {
            if (isResolved) return;
            isResolved = true;
            if (retryTimer) {
                clearTimeout(retryTimer);
                retryTimer = null;
            }
            if (proc) {
                proc.removeListener('exit', onEarlyExit);
                proc.removeListener('error', onStartError);
            }
            resolve(result);
        };

        const onEarlyExit = (code, signal) => {
            console.error(`[Electron] Python Sidecar 在就绪前退出 (code=${code}, signal=${signal})`);
            finish({
                ready: false,
                earlyExit: true,
                exitCode: code,
                reason: `进程提前退出 (code=${code})`,
                stderrTail: [...pythonStderrTail],
            });
        };

        const onStartError = (err) => {
            const msg = err && err.message ? err.message : String(err);
            console.error(`[Electron] Python Sidecar 启动错误: ${msg}`);
            finish({
                ready: false,
                earlyExit: true,
                exitCode: null,
                reason: msg,
                stderrTail: [...pythonStderrTail],
            });
        };

        if (proc) {
            proc.once('exit', onEarlyExit);
            proc.once('error', onStartError);
        }

        const check = () => {
            if (isResolved) return;
            attempt++;
            const request = http.get(`http://127.0.0.1:${API_PORT}/api/health`, (res) => {
                if (res.statusCode === 200) {
                    console.log(`[Electron] Python API 已就绪 (${attempt} 次尝试)`);
                    finish({ ready: true, earlyExit: false, stderrTail: [] });
                } else {
                    res.resume();
                    retry(`HTTP ${res.statusCode}`);
                }
            });

            request.on('error', (err) => retry(err.message));
            request.setTimeout(1000, () => {
                request.destroy();
                retry('Timeout (1s)');
            });
        };

        const retry = (reason) => {
            if (isResolved) return;
            if (attempt >= maxRetries) {
                console.error(`[Electron] Python API 启动超时 (${maxRetries} 次尝试)。原因: ${reason}`);
                finish({
                    ready: false,
                    earlyExit: false,
                    exitCode: null,
                    reason,
                    stderrTail: [...pythonStderrTail],
                });
            } else {
                if (attempt % 10 === 0) {
                    console.log(`[Electron] 正在等待 Python API... (${attempt}/${maxRetries}) - 上次原因: ${reason}`);
                }
                retryTimer = setTimeout(check, intervalMs);
            }
        };

        check();
    });
}

function stopPythonSidecar() {
    if (pythonProcess) {
        const targetProc = pythonProcess;
        const targetPid = targetProc.pid;
        pythonProcess = null;
        console.log(`[Electron] 正在响应生命周期事件，停止 Python Sidecar (PID=${targetPid})...`);
        try {
            targetProc.kill('SIGTERM');
        } catch (err) {
            console.warn(`[Electron] 发送 SIGTERM 停止 Sidecar (PID=${targetPid}) 失败:`, err && err.message ? err.message : err);
        }

        // 不再依赖会被 app.quit()/app.exit() 截断的异步 setTimeout，
        // 同步清理自身 Sidecar 子进程树，避免退出后残留孤儿进程占用端口或锁死数据库。
        if (targetPid) {
            try {
                if (process.platform === 'win32') {
                    execFileSync('taskkill', ['/T', '/F', '/PID', String(targetPid)], {
                        stdio: 'ignore',
                        windowsHide: true,
                        timeout: 5000,
                    });
                } else {
                    try {
                        process.kill(-targetPid, 'SIGKILL');
                    } catch {
                        targetProc.kill('SIGKILL');
                    }
                }
            } catch (err) {
                console.warn(`[Electron] 清理 Sidecar 进程树 (PID=${targetPid}) 结束:`, err && err.message ? err.message : err);
            }
        }
    }
}

// ─── 窗口管理 ─────────────────────────────────────

function createWindow() {
    try {
        console.log('[Electron] 正在创建主窗口...');
        const appIconPath = path.join(__dirname, 'assets', process.platform === 'win32' ? 'icon.ico' : 'icon.png');
        const windowOptions = {
            width: 1280,
            height: 800,
            minWidth: 1024,
            minHeight: 720,
            title: 'NCBI Bio-Station | 生物序列分析工作站',
            backgroundColor: '#f1f5f9',
            show: false,
            webPreferences: {
                preload: path.join(__dirname, 'preload.js'),
                contextIsolation: true,
                nodeIntegration: false,
                sandbox: true,
                backgroundThrottling: false,
            }
        };
        if (fs.existsSync(appIconPath)) {
            windowOptions.icon = appIconPath;
        }
        mainWindow = new BrowserWindow(windowOptions);

        // 注入 Content-Security-Policy 响应头（按开发/生产环境收口）
        const cspDirectives = IS_DEV
            ? [
                "default-src 'self'",
                `script-src 'self' 'unsafe-inline' 'unsafe-eval' http://localhost:${VITE_PORT} http://127.0.0.1:${VITE_PORT}`,
                "style-src 'self' 'unsafe-inline'",
                `connect-src 'self' http://127.0.0.1:${API_PORT} ws://127.0.0.1:${API_PORT} http://localhost:${API_PORT} ws://localhost:${API_PORT} http://localhost:${VITE_PORT} ws://localhost:${VITE_PORT}`,
                `img-src 'self' data: blob: http://127.0.0.1:${API_PORT} http://localhost:${API_PORT}`,
                `frame-src 'self' blob: http://127.0.0.1:${API_PORT} http://localhost:${API_PORT}`,
                "font-src 'self' data:",
                "worker-src 'self' blob:",
                "object-src 'none'",
            ].join('; ')
            : [
                "default-src 'self'",
                "script-src 'self'",
                "style-src 'self' 'unsafe-inline'",
                `connect-src 'self' http://127.0.0.1:${API_PORT} ws://127.0.0.1:${API_PORT} http://localhost:${API_PORT} ws://localhost:${API_PORT}`,
                `img-src 'self' data: blob: http://127.0.0.1:${API_PORT} http://localhost:${API_PORT}`,
                `frame-src 'self' blob: http://127.0.0.1:${API_PORT} http://localhost:${API_PORT}`,
                "font-src 'self' data:",
                "worker-src 'self' blob:",
                "object-src 'none'",
            ].join('; ');

        mainWindow.webContents.session.webRequest.onHeadersReceived((details, callback) => {
            callback({
                responseHeaders: {
                    ...details.responseHeaders,
                    'Content-Security-Policy': [cspDirectives],
                },
            });
        });

        const frontendUrl = IS_DEV
            ? `http://localhost:${VITE_PORT}`
            : `file://${resolveFrontendHtmlPath()}`;

        // 开发模式下先自检 Vite 是否可达，避免窗口白屏却没有任何日志线索
        if (IS_DEV) {
            const probe = http.get(`http://localhost:${VITE_PORT}`, (res) => {
                console.log(`[Electron] Vite 探测成功 (HTTP ${res.statusCode}) - ${frontendUrl}`);
                res.resume();
            });
            probe.on('error', (err) => {
                console.error(`[Electron] Vite 探测失败 (${frontendUrl}): ${err.message}`);
                console.error('[Electron] 若前端端口不是 5173，说明 Vite 被旧进程占用后发生了端口漂移。');
            });
            probe.setTimeout(3000, () => {
                probe.destroy();
                console.error(`[Electron] Vite 探测超时 (${frontendUrl})`);
            });
        }

        console.log(`[Electron] 加载前端: ${frontendUrl}`);
        mainWindow.loadURL(frontendUrl).catch(err => {
            console.error(`[Electron] 加载前端 URL 失败: ${err.message}`);
        });

        // 前端加载失败时明确记录，避免只看到一片空白窗口而无任何线索
        mainWindow.webContents.on('did-fail-load', (_event, errorCode, errorDescription, validatedURL) => {
            console.error(`[Electron] 前端加载失败 (${errorCode} ${errorDescription}): ${validatedURL}`);
        });

        // 捕获渲染进程异常退出（如 Windows Low Integrity Label 导致的 0x80000003 沙盒崩溃）
        mainWindow.webContents.on('render-process-gone', (_event, details) => {
            const reason = details && details.reason ? details.reason : 'unknown';
            const exitCode = details ? details.exitCode : null;
            console.error(
                `[Electron] 渲染进程异常退出: reason=${reason}, exitCode=${formatExitCode(exitCode)}`
            );
            if (exitCode === -2147483645 || reason === 'launch-failed') {
                console.error(
                    '[Electron] 诊断建议: 检测到 Chromium 沙盒映像加载拦截 (0x80000003)。请执行 '
                    + 'powershell -NoProfile -ExecutionPolicy Bypass -File scripts\\repair_integrity.ps1 '
                    + '修复 electron\\dist 目录及伴随 DLL 的 Windows 完整性标签后重启。'
                );
            }
        });

        // 拦截所有新窗口创建请求（例如 window.open），仅允许 http/https 协议外链
        mainWindow.webContents.setWindowOpenHandler(({ url }) => {
            if (isAllowedExternalUrl(url)) {
                shell.openExternal(url);
            }
            return { action: 'deny' };
        });

        // 监听下载事件（兜底保障）
        mainWindow.webContents.session.on('will-download', (_event, item, _webContents) => {
            console.log(`[Electron] 触发原生下载: ${item.getFilename()} (${item.getURL()})`);
            item.once('done', (_e, state) => {
                if (state === 'completed') {
                    console.log(`[Electron] 下载成功: ${item.getSavePath()}`);
                } else {
                    console.warn(`[Electron] 下载未完成状态: ${state}`);
                }
            });
        });

        mainWindow.once('ready-to-show', () => {
            mainWindow.show();
            console.log('[Electron] 窗口已显示');
        });

        // 兜底：页面加载异常时 ready-to-show 可能永不触发，窗口将一直隐藏，
        // 表现就是“双击后什么都没发生”。这里强制显示，让问题可见。
        setTimeout(() => {
            if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.isVisible()) {
                console.warn('[Electron] ready-to-show 未在 8 秒内触发，强制显示窗口。请检查上方前端加载日志。');
                mainWindow.show();
            }
        }, 8000);

        if (IS_DEV) {
            mainWindow.webContents.openDevTools({ mode: 'detach' });
        }

        mainWindow.on('close', (event) => {
            if (forceQuit) {
                return;
            }
            event.preventDefault();
            if (closeConfirmPending) {
                if (mainWindow && !mainWindow.isDestroyed()) {
                    if (mainWindow.isMinimized()) {
                        mainWindow.restore();
                    }
                    mainWindow.focus();
                }
                return;
            }
            closeConfirmPending = true;
            clearCloseConfirmTimer();

            const canUseRenderer = Boolean(
                mainWindow &&
                !mainWindow.isDestroyed() &&
                mainWindow.webContents &&
                !mainWindow.webContents.isDestroyed() &&
                !mainWindow.webContents.isLoading()
            );
            if (canUseRenderer) {
                try {
                    mainWindow.webContents.send('app:request-close-confirm');
                    closeConfirmFallbackTimer = setTimeout(() => {
                        closeConfirmFallbackTimer = null;
                        if (closeConfirmPending && !forceQuit) {
                            void showNativeCloseConfirmDialog(mainWindow);
                        }
                    }, 600);
                    return;
                } catch (err) {
                    console.warn('[Electron] 转发前端退出确认失败，回退原生确认框:', err && err.message ? err.message : err);
                }
            }
            void showNativeCloseConfirmDialog(mainWindow);
        });

        mainWindow.on('closed', () => {
            clearCloseConfirmTimer();
            closeConfirmPending = false;
            console.log('[Electron] 主窗口已关闭');
            mainWindow = null;
        });
    } catch (err) {
        console.error('[Electron] 创建窗口失败:', err);
    }
}

// ─── IPC 处理器 ──────────────────────────────────

ipcMain.handle('dialog:openFile', async (event, options = {}) => {
    if (!validateSender(event.senderFrame)) return null;
    const result = await dialog.showOpenDialog(mainWindow, {
        title: options.title || '打开文件',
        filters: options.filters || [{ name: 'All Files', extensions: ['*'] }],
        properties: options.properties || ['openFile']
    });
    if (result.canceled) return null;
    for (const p of result.filePaths || []) {
        const resolved = normalizeResolvedPath(p);
        if (resolved) approvedReadPaths.add(resolved.toLowerCase());
    }
    return result.filePaths;
});

ipcMain.handle('dialog:saveFile', async (event, options = {}) => {
    if (!validateSender(event.senderFrame)) return null;
    const result = await dialog.showSaveDialog(mainWindow, {
        title: options.title || '保存文件',
        defaultPath: options.defaultPath || '',
        filters: options.filters || [{ name: 'All Files', extensions: ['*'] }]
    });
    if (result.canceled || !result.filePath) return null;
    const resolved = normalizeResolvedPath(result.filePath);
    if (resolved) approvedWritePaths.add(resolved.toLowerCase());
    return result.filePath;
});

ipcMain.handle('shell:openExternal', async (event, url) => {
    if (!validateSender(event.senderFrame)) return false;
    if (!isAllowedExternalUrl(url)) {
        console.warn(`[Electron:Security] 拦截非法外部协议 URL: ${String(url)}`);
        return false;
    }
    await shell.openExternal(url);
    return true;
});

ipcMain.handle('shell:openPath', async (event, dirPath) => {
    if (!validateSender(event.senderFrame)) return 'unauthorized';
    const resolved = normalizeResolvedPath(dirPath);
    if (!resolved || isSensitiveFile(resolved)) return 'forbidden';
    const action = classifyOpenPathAction(resolved);
    if (action === 'open_dir') {
        return shell.openPath(resolved);
    }
    if (action === 'show_in_folder') {
        shell.showItemInFolder(resolved);
        return '';
    }
    console.warn(`[Electron:Security] 拦截不安全 openPath 请求: ${resolved}`);
    return 'forbidden';
});

ipcMain.handle('fs:readFile', async (event, filePath) => {
    if (!validateSender(event.senderFrame)) return null;
    if (!isSafeReadPath(filePath)) {
        console.warn(`[Electron:Security] 拦截受限文件读取请求: ${String(filePath)}`);
        return null;
    }
    try {
        return await fs.promises.readFile(path.resolve(filePath), 'utf-8');
    } catch (err) {
        console.warn(`[Electron] 读取文件失败 (${String(filePath)}):`, err && err.message ? err.message : err);
        return null;
    }
});

ipcMain.handle('fs:writeFile', async (event, filePath, content) => {
    if (!validateSender(event.senderFrame)) return false;
    if (!isSafeWritePath(filePath)) {
        console.warn(`[Electron:Security] 拦截未授权文件写入请求: ${String(filePath)}`);
        return false;
    }
    try {
        await fs.promises.writeFile(path.resolve(filePath), String(content ?? ''), 'utf-8');
        return true;
    } catch (err) {
        console.error('[Electron] 写入文本文件失败:', err);
        return false;
    }
});

ipcMain.handle('fs:writeBinaryFile', async (event, filePath, base64Data) => {
    if (!validateSender(event.senderFrame)) return false;
    if (!isSafeWritePath(filePath)) {
        console.warn(`[Electron:Security] 拦截未授权二进制写入请求: ${String(filePath)}`);
        return false;
    }
    if (typeof base64Data !== 'string') {
        console.warn('[Electron:Security] 拦截非字符串二进制写入载荷');
        return false;
    }
    try {
        const buffer = Buffer.from(base64Data, 'base64');
        if (buffer.length > MAX_BINARY_WRITE_BYTES) {
            console.warn(`[Electron:Security] 拦截超限二进制写入 (${buffer.length} bytes)`);
            return false;
        }
        await fs.promises.writeFile(path.resolve(filePath), buffer);
        return true;
    } catch (err) {
        console.error('[Electron] 写入二进制文件失败:', err);
        return false;
    }
});

ipcMain.handle('app:getApiPort', (event) => (validateSender(event.senderFrame) ? API_PORT : null));
ipcMain.handle('app:getProjectRoot', (event) => (validateSender(event.senderFrame) ? PROJECT_ROOT : null));
ipcMain.handle('app:getPreflightWarnings', (event) => (validateSender(event.senderFrame) ? preflightWarnings : []));

ipcMain.handle('app:relaunch', async (event) => {
    if (!validateSender(event.senderFrame)) return false;
    console.log('[Electron] 收到应用重启请求，正在切断 Sidecar 并重启...');
    forceQuit = true;
    isQuitting = true;
    clearTencentDocsAuthOnExit();
    try {
        stopPythonSidecar();
    } catch (err) {
        console.error('[Electron] 停止 Python Sidecar 异常:', err);
    }
    app.relaunch();
    app.exit(0);
    return true;
});

ipcMain.on('app:close-confirm-ack', (event) => {
    if (!validateSender(event.senderFrame)) return;
    clearCloseConfirmTimer();
});

ipcMain.handle('app:confirmClose', (event, shouldClose) => {
    if (!validateSender(event.senderFrame)) return false;
    clearCloseConfirmTimer();
    if (Boolean(shouldClose)) {
        finalizeAppClose();
        return true;
    }
    closeConfirmPending = false;
    return false;
});

const aiHelperManager = registerAiHelperIpc(ipcMain, {
    getProjectRoot: () => PROJECT_ROOT,
    getApiPort: () => API_PORT,
    getUserDataDir: () => (app && typeof app.getPath === 'function' ? app.getPath('userData') : path.join(PROJECT_ROOT, 'data')),
    validateSender,
});

// ─── 应用生命周期 ─────────────────────────────────

app.whenReady().then(async () => {
    try {
        console.log(`[Electron] 运行模式: ${IS_DEV ? '开发 (dev)' : '生产'}`);

        const sidecarTarget = resolveSidecarTarget();
        if (sidecarTarget.mode === 'python') {
            const preflight = await runPythonPreflight(sidecarTarget.executable, sidecarTarget.preflightScript);
            if (!preflight.ok) {
                const detailLines = [
                    `Python 解释器: ${preflight.pythonExecutable || '未找到可用解释器'}`,
                ];
                if (preflight.missingCore.length > 0) {
                    detailLines.push(`缺失核心启动模块: ${preflight.missingCore.join(', ')}`);
                }
                if (preflight.rawError) {
                    detailLines.push(`诊断详情: ${preflight.rawError}`);
                }
                detailLines.push(
                    '',
                    '请运行以下修复命令后重试：',
                    `1. 一键安装依赖: ${preflight.installCommand}`,
                    `2. 环境自愈脚本: ${preflight.repairCommand}`
                );
                const message = detailLines.join('\n');
                console.error(`[Electron] Python 启动前预检失败:\n${message}`);
                try {
                    dialog.showErrorBox('Python 运行环境自检失败', message);
                } catch (err) {
                    console.error('[Electron] 弹出预检错误框异常:', err && err.message ? err.message : err);
                }
                isQuitting = true;
                forceQuit = true;
                app.exit(1);
                return;
            }
            if (preflight.missingFeature.length > 0) {
                preflightWarnings = [
                    {
                        code: 'missing_feature_modules',
                        modules: preflight.missingFeature,
                        pythonExecutable: preflight.pythonExecutable,
                        installCommand: preflight.installCommand,
                        repairCommand: preflight.repairCommand,
                        message: `检测到 ${preflight.missingFeature.length} 个扩展 Python 模块未安装，部分扩展功能将降级。`,
                    },
                ];
                console.warn(
                    '[Electron:WARN] Python 扩展模块未就绪（不阻断启动）:',
                    preflight.missingFeature.join(', ')
                );
            } else {
                preflightWarnings = [];
            }
        } else {
            console.log(`[Electron] 检测到独立打包 Sidecar 二进制 (${sidecarTarget.executable})，跳过 Python 模块预检。`);
            preflightWarnings = [];
        }

        pythonProcess = startPythonSidecar(sidecarTarget);

        const readyState = await waitForPythonReady(pythonProcess);
        if (!readyState.ready) {
            console.error('[Electron] 无法启动 Python API 服务器，退出。');
            const tailLines = Array.isArray(readyState.stderrTail) ? readyState.stderrTail : [];
            const tailText = tailLines.join('\n');
            const missingMatch = tailText.match(/ModuleNotFoundError:\s*No module named ['"]([^'"]+)['"]/);
            const fallbackHint = sidecarTarget.executable
                ? `"${sidecarTarget.executable}" -m pip install -r requirements.txt`
                : 'python -m pip install -r requirements.txt';
            const dialogLines = [];
            if (missingMatch) {
                dialogLines.push(`后端启动时缺少 Python 模块: ${missingMatch[1]}`);
                dialogLines.push(`请执行修复命令: ${fallbackHint}`);
            } else {
                dialogLines.push(
                    readyState.earlyExit
                        ? `Python API 服务器提前退出 (${readyState.reason})。`
                        : `Python API 服务器未能在 30 秒内就绪 (${readyState.reason})。`
                );
            }
            if (tailLines.length > 0) {
                dialogLines.push('', '最近错误日志摘要:', ...tailLines.slice(-8));
            } else {
                dialogLines.push('', '请检查 electron-shell\\dev.log 与终端输出中的 [Python:ERR] 行。');
            }
            try {
                dialog.showErrorBox('后端服务启动失败', dialogLines.join('\n'));
            } catch (err) {
                console.error('[Electron] 弹出启动失败错误框异常:', err && err.message ? err.message : err);
            }
            isQuitting = true;
            forceQuit = true;
            stopPythonSidecar();
            app.exit(1);
            return;
        }

        createWindow();
    } catch (err) {
        console.error('[Electron] 启动过程发生未捕获异常:', err);
        isQuitting = true;
        forceQuit = true;
        app.exit(1);
    }
});

app.on('child-process-gone', (_event, details) => {
    const procType = details && details.type ? details.type : 'unknown';
    const reason = details && details.reason ? details.reason : 'unknown';
    const exitCode = details ? details.exitCode : null;
    if (reason !== 'clean-exit') {
        console.error(
            `[Electron] Chromium 子进程异常退出: type=${procType}, reason=${reason}, exitCode=${formatExitCode(exitCode)}`
        );
    }
});

app.on('window-all-closed', () => {
    console.log('[Electron] window-all-closed 事件触发，窗口已全部关闭');
    if (process.platform !== 'darwin') {
        forceQuit = true;
        isQuitting = true;
        clearTencentDocsAuthOnExit();
        stopPythonSidecar();
        app.quit();
    }
});

app.on('before-quit', (event) => {
    if (!forceQuit && mainWindow && !mainWindow.isDestroyed()) {
        event.preventDefault();
        mainWindow.close();
        return;
    }
    if (!isQuitting) {
        isQuitting = true;
    }
    console.log('[Electron] before-quit 事件触发');
    try { aiHelperManager.close(); } catch (_err) { /* 退出时忽略已销毁窗口 */ }
    clearTencentDocsAuthOnExit();
    stopPythonSidecar();
});

app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
        createWindow();
    }
});
