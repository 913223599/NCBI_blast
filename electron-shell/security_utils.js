'use strict';

const fs = require('fs');
const path = require('path');

const SENSITIVE_BASENAMES = new Set([
    '.mail_auth',
    '.mail_smtp_auth',
    '.sangon_auth',
    '.env',
    'config.json',
    'mail_config.json',
    'sangon_16s_config.json',
    '.biobank_secrets.json',
    '.cloud_db_secrets.json',
]);

const ALLOWED_READ_SUBDIRS = ['results', 'reports', 'data', 'temp', 'storage', 'resources', 'test_data'];
const ALLOWED_WRITE_SUBDIRS = ['results', 'reports', 'data', 'temp'];

const BLOCKED_OPEN_EXTENSIONS = new Set([
    '.exe', '.bat', '.cmd', '.ps1', '.psm1', '.vbs', '.vbe', '.js', '.jse',
    '.wsf', '.wsh', '.hta', '.msi', '.msp', '.scr', '.com', '.pif', '.cpl',
    '.reg', '.lnk', '.jar', '.sh', '.appimage',
]);

function normalizeResolvedPath(targetPath) {
    if (typeof targetPath !== 'string' || !targetPath.trim() || targetPath.includes('\0')) {
        return null;
    }
    return path.resolve(targetPath);
}

function isInsideDir(targetPath, baseDir) {
    if (!baseDir) return false;
    const rel = path.relative(path.resolve(baseDir), path.resolve(targetPath));
    return rel !== '' && !rel.startsWith('..') && !path.isAbsolute(rel);
}

function isSensitiveFile(resolvedPath) {
    const base = path.basename(resolvedPath).toLowerCase();
    if (SENSITIVE_BASENAMES.has(base)) return true;
    const lowered = resolvedPath.toLowerCase();
    return lowered.includes(`${path.sep}.ssh${path.sep}`)
        || lowered.includes(`${path.sep}.git${path.sep}`)
        || lowered.includes(`${path.sep}.aws${path.sep}`);
}

function isAllowedExternalUrl(rawUrl) {
    if (typeof rawUrl !== 'string' || !rawUrl.trim()) return false;
    try {
        const parsed = new URL(rawUrl);
        return parsed.protocol === 'http:' || parsed.protocol === 'https:';
    } catch {
        return false;
    }
}

/**
 * 严格白名单文件读取守卫：
 * 仅允许用户经原生对话框显式授权的路径、工作区受控数据子目录及应用 DATA_DIR 内非敏感文件。
 */
function isSafeReadPath(targetPath, { projectRoot = '', dataDir = '', approvedReadPaths = null } = {}) {
    const resolved = normalizeResolvedPath(targetPath);
    if (!resolved || isSensitiveFile(resolved)) return false;
    if (approvedReadPaths && approvedReadPaths.has(resolved.toLowerCase())) {
        return true;
    }
    if (dataDir && isInsideDir(resolved, dataDir)) {
        return true;
    }
    if (projectRoot) {
        return ALLOWED_READ_SUBDIRS.some((sub) => isInsideDir(resolved, path.join(projectRoot, sub)));
    }
    return false;
}

function isSafeWritePath(targetPath, { projectRoot = '', dataDir = '', approvedWritePaths = null } = {}) {
    const resolved = normalizeResolvedPath(targetPath);
    if (!resolved || isSensitiveFile(resolved)) return false;
    if (approvedWritePaths && approvedWritePaths.has(resolved.toLowerCase())) {
        return true;
    }
    if (dataDir && isInsideDir(resolved, dataDir)) {
        return true;
    }
    if (projectRoot) {
        return ALLOWED_WRITE_SUBDIRS.some((sub) => isInsideDir(resolved, path.join(projectRoot, sub)));
    }
    return false;
}

/**
 * 对 shell:openPath 入参分级，避免在 Windows 下误触发可执行脚本/程序运行：
 * - 目录：返回 'open_dir'，使用 shell.openPath 打开目录
 * - 普通非可执行文件：返回 'show_in_folder'，仅在资源管理器中定位选中
 * - 敏感文件或可执行扩展名或不存在路径：返回 'forbidden'
 */
function classifyOpenPathAction(targetPath) {
    const resolved = normalizeResolvedPath(targetPath);
    if (!resolved || isSensitiveFile(resolved)) return 'forbidden';
    let stat;
    try {
        stat = fs.statSync(resolved);
    } catch {
        return 'forbidden';
    }
    if (stat.isDirectory()) {
        return 'open_dir';
    }
    const ext = path.extname(resolved).toLowerCase();
    if (BLOCKED_OPEN_EXTENSIONS.has(ext)) {
        return 'forbidden';
    }
    return 'show_in_folder';
}

/**
 * 解析主进程日志文件路径：
 * - 开发态写至 electron-shell/dev.log
 * - 打包态写至用户可写目录（logs/userData），避开只读 app.asar
 */
function resolveMainLogFile({ isPackaged = false, dirName = __dirname, logsDir = '', userDataDir = '' } = {}) {
    if (isPackaged) {
        const writableBase = (logsDir && String(logsDir).trim())
            || (userDataDir && String(userDataDir).trim())
            || process.env.TEMP
            || process.env.TMP
            || '';
        if (writableBase) {
            return path.join(writableBase, 'electron-main.log');
        }
    }
    return path.join(dirName, 'dev.log');
}

module.exports = {
    SENSITIVE_BASENAMES,
    ALLOWED_READ_SUBDIRS,
    ALLOWED_WRITE_SUBDIRS,
    BLOCKED_OPEN_EXTENSIONS,
    normalizeResolvedPath,
    isInsideDir,
    isSensitiveFile,
    isAllowedExternalUrl,
    isSafeReadPath,
    isSafeWritePath,
    classifyOpenPathAction,
    resolveMainLogFile,
};
