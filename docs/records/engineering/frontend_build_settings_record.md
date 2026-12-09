# 系统设置「前端构建更新」研发记录

## 背景

局域网远程访问一直显示旧界面：桌面端可能跑的是 Vite dev（源码最新），而局域网共享固定读 `src/web-next/dist` 静态包。原先只能在服务器机器上手动 `npm run build` + 重启应用，现场用户没有终端，界面永远停在旧构建。

## 实现

### 后端（`src/backend/services/frontend_build.py`）

- `get_frontend_build_status()`：返回当前 LAN 实际使用的前端目录、入口资产哈希（从 `index.html` 解析 `assets/index-*.js`）、构建时间、npm 是否可用、是否正在构建、上次构建结果。
- `rebuild_frontend()`：在 `src/web-next` 执行 `npm run build`，捕获输出尾部（最多 120 行），返回耗时、退出码、日志、构建后的入口哈希；同一时刻只允许一个构建任务（`threading.Lock`）。
- 不可用场景给出可读原因：找不到 npm、当前是安装包运行（无 `src/web-next` 源码）、已有构建进行中、超时。

### 路由（`src/backend/routes/settings.py`）

- `GET /api/settings/frontend-build`：读取构建状态。
- `POST /api/settings/frontend-build`：触发重建，**仅允许本机回环地址**（`127.0.0.1` / `::1` / `localhost`），局域网客户端调用返回 403。

### 前端

- 桥接层 `settingsAndStrain.ts` 新增 `get_frontend_build_status` / `rebuild_frontend` 与 `FrontendBuildStatus` / `FrontendBuildResult` 类型。
- 「设置 → 系统参数」新增「前端构建更新」卡片：展示当前入口文件、构建时间、静态目录；一键「重新构建前端」（二次确认 + 构建中状态 + 日志尾部）；安装包运行或缺少 npm 时按钮置灰并给出说明。
- 构建完成后提示「局域网访问刷新页面即可看到最新界面」。

## 验证

- `tests/test_frontend_build.py`（3 例）：状态解析、构建成功/失败、缺 npm 与缺源码的不可用分支（mock `subprocess`，不真实执行 npm）。
- 真实调用一次 `rebuild_frontend()`：成功，耗时约 31s，入口从 `assets/index-CJA3sw8O.js` 更新为 `assets/index-Dtuw_1rU.js`。
- `ruff` / `pyright` / `eslint` / `vue-tsc` 均通过。

## 使用注意

- 仓库运行：点击后即重建仓库 `dist`，LAN 共享按请求读文件，刷新远程页面即可。
- 安装包运行：`dist` 是打包快照（`resources/web-next-dist`），客户端无法重建，需在开发仓库构建后重新出安装包。
- 若浏览器仍显示旧界面，先 Ctrl+F5；服务端已对 `index.html` 增加 `no-store`，正常情况下不会缓存旧入口。
