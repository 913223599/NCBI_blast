# 远程扫码登录（局域网弹二维码）研发记录

## 背景

局域网访问时点击「打开浏览器扫码登录」，Playwright 以 `headless=False` 在**服务器桌面**弹窗，远程客户端看不到，无法完成扫码。产品决定先做方案 A：**把二维码回传到远程页面展示，登录会话仍由服务器共享**；B（按客户端隔离会话）/C（账号级权限隔离）后续再扩展。

## 实现

### 后端（`tencent_docs_browser.py` + `biobank_connectors.py`）

- 新增远程登录会话（进程内注册表，线程安全）：
  - `POST /api/biobank/connectors/{id}/login-session`：启动 headless 浏览器后台线程，返回 `session_id`；
  - `GET .../login-session/{sid}`：轮询状态与二维码；
  - `DELETE .../login-session/{sid}`：取消并释放浏览器。
- 会话绑定 `X-Client-ID`：其他客户端读取/取消返回 403；不返回 `profile_dir`/cookies。
- 登录流程：headless 打开目标文档 → 点击「Log in now」→ 点击服务协议「Agree」→ 等待微信/企业微信二维码 iframe → 截取二维码（按 `img.qrcode`/canvas 等元素，过滤纯白占位图，失败才整页截图兜底）→ 扫码成功后写入原有 profile 会话并标记 `success`。
- 登录成功判定要求 URL 为真正的文档路径（`/sheet/`、`/doc/` 等）且不在登录门禁，避免 `docs.qq.com` 首页匿名 Cookie 造成误判。
- 会话超时 60–600 秒可配；最多保留 20 个，10 分钟后清理；二维码变化时自动更新。

### 前端

- 新增 `RemoteLoginQrModal.vue`：展示二维码、状态、倒计时，支持刷新/取消；扫码成功自动关闭。
- `useConnectorsWorkspace.launchBrowserLogin`：局域网/远程访问（hostname 非 localhost）改为打开二维码弹窗；本机仍走原服务器可见浏览器流程。
- 弹窗显著提示「服务器共享登录会话，局域网所有用户共用该登录态」。

## 安全与限制

- 二维码为短时凭证：不落日志、不返回 profile 路径、按 client id 绑定。
- 共享会话下无法区分谁扫码、谁推送；推送/拉取审计仍依赖 `operator` 字段，不可作为权限依据。
- 当前局域网 API 无账号体系，任何 LAN 设备可访问其它接口；真正的权限隔离需要方案 B/C。

## 验证

- `tests/test_biobank_remote_login.py`（3 例）：会话客户端绑定/取消、路由返回二维码与 403、二维码截图数据 URL。
- 真实连接器 smoke：headless 打开真实文档 URL → 点击登录 → 同意协议 → 捕获 203×202 微信二维码（可扫描），状态 `waiting_scan`，取消后会话结束。
- 前端：`RemoteLoginQrModal` 3 例（创建/成功/关闭取消）；strain + settings 126 passed；`vue-tsc`/`eslint`/`pyright` 0 error。


## 扫码后需要选择账号/企业（补充）

实际扫码后，腾讯文档可能先停在「扫描成功，请在微信中确认」或「选择账号/企业」页面，headless 浏览器无法自动继续。处理：

1. 检测到「扫描成功/已扫码/请在微信中确认」或二维码消失后，切换为 **scanned** 状态，不再显示二维码；
2. 每 2 秒回传当前页面截图（JPEG，含 iframe 内容），远程弹窗把截图作为可点击页面展示；
3. 用户在截图上点选账号/企业/「进入」按钮 → `POST /login-session/{sid}/click` 传相对坐标 → 登录线程用 `page.mouse.click` 执行；
4. 页面进入真实文档路径后标记成功，弹窗关闭。

会话仍绑定 `X-Client-ID`，点击接口同样校验；截图只返回给发起客户端。多身份场景由用户在截图上自行点选，不再假设“第一个账号”。
