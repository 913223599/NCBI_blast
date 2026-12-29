/**
 * Electron Builder 统一打包配置（动态读取根目录 version.json 单一事实源）
 * 用法：cd electron-shell && npm run dist
 */
const fs = require('node:fs')
const path = require('node:path')

const repoRoot = path.resolve(__dirname, '..')
const versionMeta = JSON.parse(
  fs.readFileSync(path.join(repoRoot, 'version.json'), 'utf-8')
)

const productName = typeof versionMeta.name === 'string' && versionMeta.name.trim()
  ? versionMeta.name.trim()
  : 'NCBI Bio-Station'
const appVersion = typeof versionMeta.version === 'string' ? versionMeta.version.trim() : ''
if (!/^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$/.test(appVersion)) {
  throw new Error(`version.json 缺少有效的语义化版本号: ${JSON.stringify(versionMeta.version)}`)
}

const extraResources = [
  {
    from: '../version.json',
    to: 'version.json',
  },
  {
    from: '../src/web-next/dist',
    to: 'web-next-dist',
  },
  {
    from: '../src/resources',
    to: 'src/resources',
  },
  {
    from: '../resources/help',
    to: 'resources/help',
  },
  {
    from: '../mail_config.default.json',
    to: 'mail_config.default.json',
  },
  {
    from: '../detection_report_config.default.json',
    to: 'detection_report_config.default.json',
  },
  {
    from: '../requirements.txt',
    to: 'requirements.txt',
  },
  {
    from: '../requirements-optional.txt',
    to: 'requirements-optional.txt',
  },
]

const ngcsNativeDir = path.join(repoRoot, 'tools', 'runtime', 'ngcs')
if (fs.existsSync(ngcsNativeDir)) {
  extraResources.push({
    from: '../tools/runtime/ngcs',
    to: 'tools/runtime/ngcs',
    filter: [
      'ngcs_cxx_engine',
      'ngcs_cxx_engine.exe',
      'ngcs_cxx_engine.meta.json',
      'ngcs_cxx_engine.exe.meta.json',
    ],
  })
}

/** @type {import('electron-builder').Configuration} */
module.exports = {
  appId: 'org.ncbi.biostation.desktop',
  productName,
  copyright: 'Copyright (c) NCBI Bio-Station Contributors',
  extraMetadata: {
    version: appVersion,
  },
  directories: {
    output: '../dist/electron',
    buildResources: 'assets',
  },
  files: [
    'main.js',
    'preload.js',
    'security_utils.js',
    'ai_helper_window.js',
    'package.json',
    'assets/icon.ico',
    'assets/icon.png',
    '!**/*.log*',
    '!**/*.old',
  ],
  extraResources,
  asar: true,
  win: {
    icon: 'assets/icon.ico',
    target: [
      { target: 'nsis', arch: ['x64'] },
      { target: 'portable', arch: ['x64'] },
    ],
    artifactName: '${productName}-${version}-${arch}-${target}.${ext}',
  },
  nsis: {
    oneClick: false,
    allowToChangeInstallationDirectory: true,
    createDesktopShortcut: true,
    createStartMenuShortcut: true,
  },
}
