/**
 * 版本号单一事实源管理、同步与防硬编码校验工具（唯一源：根目录 version.json）
 *
 * 用法：
 *   node scripts/sync_version.mjs --check                # 校验 3 处 package.json 一致性 + 反硬编码源码扫描
 *   node scripts/sync_version.mjs --write                # 将 version.json 同步写入 3 处 package.json
 *   node scripts/sync_version.mjs --set 2.4.0            # 更新 version.json 至指定版本并自动同步 3 处清单
 *   node scripts/sync_version.mjs --bump patch|minor|major  # 按语义化版本递增并自动同步 3 处清单
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const repoRoot = path.resolve(__dirname, '..')
const versionFile = path.join(repoRoot, 'version.json')

const SEMVER_RE = /^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$/
const HARDCODED_SEMVER_RE = /['"][1-9]\d*\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?['"]/g

const PACKAGE_TARGETS = [
  path.join(repoRoot, 'package.json'),
  path.join(repoRoot, 'electron-shell', 'package.json'),
  path.join(repoRoot, 'src', 'web-next', 'package.json'),
]

const SOURCE_GUARDS = [
  'src/utils/app_metadata.py',
  'electron-shell/main.js',
  'electron-shell/electron-builder.config.js',
  'src/web-next/src/utils/appMeta.ts',
]

function readArgValue(flag) {
  const idx = process.argv.indexOf(flag)
  if (idx === -1) return null
  return process.argv[idx + 1] ?? ''
}

function bumpSemver(current, part) {
  const match = /^(\d+)\.(\d+)\.(\d+)/.exec(current)
  if (!match) {
    throw new Error(`当前版本号不符合 X.Y.Z 格式，无法自动递增: ${current}`)
  }
  const major = Number(match[1])
  const minor = Number(match[2])
  const patch = Number(match[3])
  if (part === 'major') return `${major + 1}.0.0`
  if (part === 'minor') return `${major}.${minor + 1}.0`
  if (part === 'patch') return `${major}.${minor}.${patch + 1}`
  throw new Error(`不支持的递增粒度 "${part}"，仅支持 patch | minor | major`)
}

const meta = JSON.parse(fs.readFileSync(versionFile, 'utf-8'))
let expectedVersion = String(meta.version || '').trim()
if (!SEMVER_RE.test(expectedVersion)) {
  console.error(`version.json 缺少有效的语义化版本号: ${JSON.stringify(meta.version)}`)
  process.exit(1)
}

const setArg = readArgValue('--set')
const bumpArg = readArgValue('--bump')
let writeMode = process.argv.includes('--write')

if (setArg !== null && bumpArg !== null) {
  console.error('参数冲突：--set 与 --bump 不能同时指定')
  process.exit(1)
}

if (setArg !== null) {
  const nextVer = setArg.trim()
  if (!SEMVER_RE.test(nextVer)) {
    console.error(`--set 参数不是合法语义化版本号: ${setArg}`)
    process.exit(1)
  }
  if (nextVer !== expectedVersion) {
    meta.version = nextVer
    fs.writeFileSync(versionFile, JSON.stringify(meta, null, 2) + '\n', 'utf-8')
    console.log(`[VERSION] version.json: ${expectedVersion} -> ${nextVer}`)
    expectedVersion = nextVer
  }
  writeMode = true
} else if (bumpArg !== null) {
  const nextVer = bumpSemver(expectedVersion, bumpArg.trim().toLowerCase())
  meta.version = nextVer
  fs.writeFileSync(versionFile, JSON.stringify(meta, null, 2) + '\n', 'utf-8')
  console.log(`[VERSION] version.json: ${expectedVersion} -> ${nextVer}`)
  expectedVersion = nextVer
  writeMode = true
}

let hasFailure = false

for (const pkgPath of PACKAGE_TARGETS) {
  const pkg = JSON.parse(fs.readFileSync(pkgPath, 'utf-8'))
  const relPath = path.relative(repoRoot, pkgPath)
  if (pkg.version !== expectedVersion) {
    if (writeMode) {
      pkg.version = expectedVersion
      fs.writeFileSync(pkgPath, JSON.stringify(pkg, null, 2) + '\n', 'utf-8')
      console.log(`[SYNC] ${relPath} -> ${expectedVersion}`)
    } else {
      console.error(`[MISMATCH] ${relPath}: ${pkg.version} !== ${expectedVersion}`)
      hasFailure = true
    }
  } else {
    console.log(`[OK] ${relPath} == ${expectedVersion}`)
  }
}

for (const relSrc of SOURCE_GUARDS) {
  const absSrc = path.join(repoRoot, relSrc)
  const content = fs.readFileSync(absSrc, 'utf-8')
  const matches = content.match(HARDCODED_SEMVER_RE)
  if (matches && matches.length > 0) {
    console.error(`[HARDCODED] ${relSrc} 残留硬编码版本号字面量: ${matches.join(', ')}`)
    hasFailure = true
  } else {
    console.log(`[CLEAN] ${relSrc} 无硬编码版本号`)
  }
}

if (hasFailure) {
  process.exit(1)
}
