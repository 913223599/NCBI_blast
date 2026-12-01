---
name: release-and-versioning
description: >-
  NCBI Bio-Station 语义化版本单一事实源管理、提交前全栈自检与 Electron 35 桌面端打包发布标准流程。
  在递增或修改版本号、执行 git commit 前核查或构建 Windows 安装包与便携版时启用本技能。
---

# 版本控制、提交自检与桌面端打包流程

本项目以根目录 [version.json](../../../version.json) 作为唯一版本号真相源，禁止手动散改多个包清单或在代码中硬编码版本号。

## 1. 语义化版本更新与同步步骤

仅当用户要求递增版本号或执行 `git commit` 前按 SemVer 规则更新版本（补丁修复递 `PATCH`、新功能递 `MINOR`、重大不兼容变更递 `MAJOR`；涉及大跨度版本跃迁先向用户确认）：

```powershell
# 1. 自动递增（示例：patch / minor / major）或手动指定精确版本
node scripts/sync_version.mjs --bump patch
# 或指定版本：
# node scripts/sync_version.mjs --set 2.3.2

# 2. 若直接编辑了 version.json，执行写回同步 3 处 package.json
node scripts/sync_version.mjs --write

# 3. 强校验一致性与 4 处运行时兜底文件无硬编码字面量
node scripts/sync_version.mjs --check
```

受同步校验的清单与运行时文件：
- 包清单：根目录 `package.json`、`electron-shell/package.json`、`src/web-next/package.json`
- 运行时兜底（禁止写死版本字面量）：`src/utils/app_metadata.py`、`electron-shell/main.js`、`electron-shell/electron-builder.config.js`、`src/web-next/src/utils/appMeta.ts`

## 2. 提交前（Pre-Commit）安全与门禁检查

1. 确认未跟踪敏感本地配置与废旧二进制：
   ```powershell
   git ls-files config.json mail_config.json .idea
   ```
   （正常应无任何输出）
2. 运行全栈门禁（参考 [docs/RELEASE_CHECKLIST.md](../../../docs/RELEASE_CHECKLIST.md)）：
   ```powershell
   npm run verify
   ```
   若当前无外网访问 `modern-web-guidance@latest`，可执行离线等效检查：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/verify_all.ps1 -SkipLegacyScan
   ```
3. 核查新增文档是否按类别归档并已在 `docs/INDEX.md` 登记，再执行 `git status` 检查暂存区。

## 3. Electron 35 桌面端打包流程

完成上述门禁通过后再构建生产分发包：

```powershell
# 1. 构建最新前端静态产物 (src/web-next/dist/)
npm run build

# 2. 进入 Electron 壳验证与构建安装器/便携版
Push-Location electron-shell
npx electron-builder --config electron-builder.config.js --dir   # 目录预检
npx electron-builder --config electron-builder.config.js         # 生成 NSIS 与 Portable 产物
Pop-Location
```
