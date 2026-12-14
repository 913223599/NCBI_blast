import os
import socket
import logging
from typing import Optional
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

logger = logging.getLogger("lan_share")

_NO_STORE_HEADERS = {"Cache-Control": "no-cache, no-store, must-revalidate"}


def resolve_dist_dir(project_root: Path, *, env_dir: Optional[str] = None) -> Optional[Path]:
    """解析前端静态目录，兼容「仓库运行」与「打包安装」两种布局，取 index.html 最新的一份。

    优先级：环境变量 NCBI_WEB_DIST → 仓库 src/web-next/dist → 安装目录 web-next-dist
    （打包时 electron-builder 会把 dist 复制到 resources/web-next-dist，
    而 Python 侧从 resources/app/src/backend 运行时 project_root 是 resources/app）。
    """
    if env_dir and str(env_dir).strip():
        env_path = Path(str(env_dir).strip())
        if (env_path / "index.html").is_file():
            return env_path

    candidates = [
        Path(project_root) / "src" / "web-next" / "dist",
        Path(project_root).parent / "web-next-dist",
        Path(project_root) / "web-next-dist",
    ]
    existing = [path for path in candidates if (path / "index.html").is_file()]
    if not existing:
        return None
    return max(existing, key=lambda path: (path / "index.html").stat().st_mtime)


def resolve_safe_dist_file(dist_path: Path, full_path: str) -> Optional[Path]:
    """
    安全解析静态分发目录内的目标文件路径，彻底阻断路径穿越攻击（如 ../../config.json）。
    仅当目标真实路径严格位于 dist_path 目录内部且为普通文件时返回其绝对路径。
    """
    if not full_path or "\x00" in full_path:
        return None
    normalized = full_path.replace("\\", "/").lstrip("/")
    if not normalized or normalized.startswith("/") or ".." in Path(normalized).parts:
        return None
    try:
        dist_root = dist_path.resolve()
        candidate = (dist_root / normalized).resolve()
        if not candidate.is_relative_to(dist_root):
            return None
        if candidate.exists() and candidate.is_file():
            return candidate
    except Exception:
        return None
    return None


class LanShareManager:
    """
    局域网共享管理模块
    单一职责：负责将前端静态资源挂载到 FastAPI，并在局域网暴露服务入口以支持其它设备访问。
    """
    def __init__(self, app: Optional[FastAPI] = None):
        self.app = app
        # 解析项目根目录 (src/backend/lan_share.py -> src/backend -> src -> root)
        self.project_root = Path(__file__).resolve().parent.parent.parent
        resolved = resolve_dist_dir(self.project_root, env_dir=os.environ.get("NCBI_WEB_DIST"))
        self.dist_path = resolved or (self.project_root / 'src' / 'web-next' / 'dist')
        if resolved is not None:
            logger.info("局域网共享前端目录: %s", resolved)
        else:
            logger.warning("未找到可用的前端构建目录（仓库 dist 或安装包 web-next-dist）")

    def setup(self):
        """挂载前端静态文件，实现局域网共享访问"""
        if self.app is None:
            logger.warning("未注入 FastAPI app 实例，无法挂载局域网静态服务")
            return

        if not self.dist_path.exists():
            logger.warning(f"前端构建目录不存在，无法启用局域网共享服务: {self.dist_path}")
            return
            
        from ..utils.config_manager import get_config_manager
        app = self.app
        
        # 1. 定义检查函数
        def is_shared():
            return get_config_manager().get_config_value("lan_share", False)

        # 2. 根请求下发 index.html 首页
        @app.get("/")
        async def serve_root():
            if not is_shared():
                raise HTTPException(status_code=403, detail="LAN Share is disabled")
            
            index_path = self.dist_path / "index.html"
            if index_path.exists():
                return FileResponse(
                    str(index_path), 
                    headers=_NO_STORE_HEADERS
                )
            return {"status": "lan_share_active_but_ui_missing"}
        
        # 3. 拦截 SPA 路由
        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str):
            if not is_shared():
                raise HTTPException(status_code=403, detail="LAN Share is disabled")
                
            if full_path.startswith("api/") or full_path.startswith("ws"):
                raise HTTPException(status_code=404, detail="API or WS Not Found")

            if "\x00" in full_path or ".." in Path(full_path.replace("\\", "/")).parts:
                raise HTTPException(status_code=403, detail="Forbidden path traversal")

            safe_file = resolve_safe_dist_file(self.dist_path, full_path)
            if safe_file is not None:
                return FileResponse(str(safe_file))

            index_path = self.dist_path / "index.html"
            if index_path.exists():
                return FileResponse(str(index_path), headers=_NO_STORE_HEADERS)
            raise HTTPException(status_code=404, detail="Resource Not Found")
        
        # 4. 挂载已编译静态资源 (注意：StaticFiles 挂载是底层的，通常不建议在里面做动态鉴权，但可以通过 Middleware 处理。
        # 此处我们让主路由拦截掉大部分访问即可)
        assets_path = self.dist_path / "assets"
        if assets_path.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_path)), name="assets")

    @staticmethod
    def get_local_ips() -> list[str]:
        """动态探测并获取本机所有物理局域网 IP 地址"""
        ips: list[str] = []
        try:
            # 获取所有网络接口信息
            hostname = socket.gethostname()
            addr_infos = socket.getaddrinfo(hostname, None)
            for info in addr_infos:
                sockaddr = info[4]
                if isinstance(sockaddr, tuple) and len(sockaddr) > 0:
                    ip_str = str(sockaddr[0])
                    # 过滤 IPv6 和 回环地址
                    if ":" not in ip_str and not ip_str.startswith("127."):
                        # 过滤常见的虚拟网段 (如 Clash 的 198.18.x.x)
                        if not ip_str.startswith("198.18."):
                            ips.append(ip_str)
            
            # 兜底方案：通过 UDP 连接尝试解析主要出口 IP
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                primary_ip = str(s.getsockname()[0])
                if primary_ip not in ips and not primary_ip.startswith("198.18."):
                    ips.insert(0, primary_ip)
        except Exception as _exc:
            logger.debug("UDP 探测本机首选网卡 IP 失败: %s", _exc)
        
        return list(set(ips)) if ips else ["127.0.0.1"]

    def print_share_info(self, port: int):
        """将局域网访问地址格式化打印在终端控制台上供用户获取"""
        all_ips = self.get_local_ips()
        
        logger.info("\n" + "═"*60)
        logger.info("  [LAN] 局域网共享已就绪！ (LAN Share Ready)")
        logger.info("  同网络的外部设备可通过以下地址访问此工作台：")
        for ip in all_ips:
            logger.info(f"  ->  http://{ip}:{port}")
        
        # 检查 dist 目录是否存在，给用户提醒
        if not self.dist_path.exists():
            logger.warning("  [!] 警告：检测到项目未进行 Build，局域网用户可能无法加载界面。")
            logger.warning("  请运行 `npm run build` 生成生产环境静态资源。")
            
        logger.info("═"*60 + "\n")
