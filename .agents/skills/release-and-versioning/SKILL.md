---
name: release-and-versioning
description: >-
  NCBI Bio-Station 语义化版本单一事实源管理、提交前全栈自检与 Electron 35 桌面端打包发布标准流程。
  在递增或修改版本号、执行 git commit 前核查或构建 Windows 安装包与便携版时启用本技能。
---

# 版本同步、提交门禁与 Electron 打包流程

## 1. 版本单一事实源同步
根目录 [version.json](../../../version.json) 同步 3 份包清单（`package.json`、`electron-shell/package.json`、`src/web-next/package.json`）及 4 处运行时兜底（`src/utils/app_metadata.py`、`electron-shell/main.js`、`electron-shell/electron-builder.config.js`、`src/web-next/src/utils/appMeta.ts`，禁写死字面量）：

```powershell
# 递增 (patch/minor/major) 或指定版本，再校验一致性
node scripts/sync_version.mjs --bump patch    # 或 --set 2.3.2；手改 version.json 则用 --write
node scripts/sync_version.mjs --check
```

## 2. 提交前门禁与环境核查
核查 [docs/RELEASE_CHECKLIST.md](../../../docs/RELEASE_CHECKLIST.md)、确认新文档已入 `docs/INDEX.md` 并执行：

```powershell
git ls-files config.json mail_config.json .idea        # 应无输出
.\.venv\Scripts\python.exe src\utils\verify_and_install_deps.py --preflight-json  # 须 ok=true, missing_core=[]
npm run verify                                         # 离线无外网等效：powershell -NoProfile -ExecutionPolicy Bypass -File scripts/verify_all.ps1 -SkipLegacyScan
```

## 3. Electron 35 打包发布
确认 `electron-shell/electron-builder.config.js` 的 `extraResources` 已包含 `requirements.txt` 与 `requirements-optional.txt` 以供运行期环境自检，随后构建：

```powershell
npm run build
Push-Location electron-shell
npx electron-builder --config electron-builder.config.js --dir   # 目录预检
npx electron-builder --config electron-builder.config.js         # 构建 NSIS 与 Portable
Pop-Location
```
