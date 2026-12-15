# -*- coding: utf-8 -*-
"""mail_download 配置加载

配置独立存放在 <项目根>/mail_config.json（不写入主 config.json）。
授权码不进入 mail_config.json：优先读取独立密钥文件 .mail_auth / .mail_smtp_auth
（已被 .gitignore 忽略，可在界面中编辑），其次读取环境变量 YS_MAIL_AUTH_CODE。
"""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

DEFAULT_ATTACHMENT_EXTS = [".fasta", ".fa", ".fna", ".fas", ".fsa", ".seq", ".txt"]


@dataclass
class MailConfig:
    # IMAP 连接（默认留空，由用户本地 mail_config.json 配置，严禁硬编码真实个人邮箱）
    imap_server: str = "imap.qq.com"
    imap_port: int = 993
    account: str = ""
    auth_code_env: str = "YS_MAIL_AUTH_CODE"
    # 附件筛选（白名单为空表示不限发件人）
    sender_whitelist: List[str] = field(default_factory=list)
    subject_keywords: List[str] = field(default_factory=list)
    attachment_exts: List[str] = field(default_factory=lambda: list(DEFAULT_ATTACHMENT_EXTS))
    max_attach_size_mb: int = 200
    # 行为
    since_days: int = 7
    download_dir: str = "results/email_downloads"
    mark_seen: bool = False
    socket_timeout: int = 60
    batch_size: int = 200
    # 落地后可选回调：调用注释 pipeline 的入口（预留，见 docs）
    on_download_cmd: Optional[str] = None
    # SMTP 回传（结果打包发回）
    smtp_server: str = "smtp.163.com"
    smtp_port: int = 465
    smtp_account: str = ""
    smtp_auth_code_env: str = "YS_MAIL_SMTP_AUTH_CODE"
    smtp_display_name: str = "NCBI Bio-Station 注释服务"
    reply_to: str = ""  # 结果回传默认收件人
    send_dir: str = "results/email_sends"
    # 自动报告元数据（按需在 mail_config.json 配置）
    report_company: str = ""
    report_no_prefix: str = "ANNO"

    # 授权码密钥文件（相对路径基于配置文件所在目录；已加入 .gitignore，不入库）
    auth_code_file: str = ".mail_auth"
    smtp_auth_code_file: str = ".mail_smtp_auth"
    # 配置文件所在目录（由 load_config 注入，用于解析密钥文件相对路径）
    config_dir: str = ""

    def _resolve_secret_path(self, name: str) -> Optional[Path]:
        if not name:
            return None
        p = Path(name)
        if p.is_absolute():
            return p
        base = Path(self.config_dir) if self.config_dir else PROJECT_ROOT
        return base / p

    def _read_secret_file(self, name: str) -> Optional[str]:
        p = self._resolve_secret_path(name)
        if p is None or not p.is_file():
            return None
        try:
            value = p.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return None
        return value or None

    @property
    def auth_code(self) -> Optional[str]:
        """IMAP 授权码：密钥文件优先（界面可编辑），其次环境变量。"""
        val = self._read_secret_file(self.auth_code_file) or os.environ.get(self.auth_code_env) or ""
        cleaned = val.strip()
        return cleaned or None

    @property
    def smtp_auth_code(self) -> Optional[str]:
        """SMTP 授权码：独立密钥文件 > 环境变量 > 与收件账号相同时复用 IMAP 授权码。"""
        raw = self._read_secret_file(self.smtp_auth_code_file) or os.environ.get(self.smtp_auth_code_env) or ""
        code = raw.strip()
        if code:
            return code
        if self.smtp_account and self.smtp_account.strip() == self.account.strip():
            return self.auth_code
        return None

    @property
    def resolved_download_dir(self) -> Path:
        d = Path(self.download_dir)
        return d if d.is_absolute() else PROJECT_ROOT / d

    @property
    def resolved_send_dir(self) -> Path:
        d = Path(self.send_dir)
        return d if d.is_absolute() else PROJECT_ROOT / d

    @classmethod
    def from_dict(cls, data: dict) -> "MailConfig":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        clean = {k: v for k, v in data.items() if k in known}
        return cls(**clean)


def load_config(config_path: Optional[str] = None, require_imap_auth: bool = True) -> MailConfig:
    """加载 mail_config.json；文件不存在时返回默认配置（测试/演练可用）。

    require_imap_auth=False 用于纯回传（打包+SMTP 发送）场景：
    不需要 IMAP 授权码，只校验 SMTP 授权码由发送器按需检查。
    """
    path = Path(config_path) if config_path else (PROJECT_ROOT / "mail_config.json")
    if not path.exists():
        return MailConfig()
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    cfg = MailConfig.from_dict(data)
    cfg.config_dir = str(path.resolve().parent)
    if require_imap_auth and not str(cfg.account or "").strip():
        raise RuntimeError(
            "未配置收件邮箱账号：请前往「邮件注释回传 → 邮箱配置」填写收件账号并保存，或在 mail_config.json 中填写 account。"
        )
    if require_imap_auth and cfg.auth_code is None:
        raise RuntimeError(
            f"未找到邮箱授权码：请在界面中填写授权码（写入 {cfg.auth_code_file}），"
            f"或设置环境变量 {cfg.auth_code_env}（QQ 邮箱 IMAP 授权码）。"
        )
    return cfg


def dump_example(path: Optional[Path] = None) -> Path:
    """写出 mail_config.example.json 模板。"""
    target = path or PROJECT_ROOT / "mail_config.example.json"
    example = {
        "imap_server": "imap.qq.com",
        "imap_port": 993,
        "account": "user@example.com",
        "auth_code_env": "YS_MAIL_AUTH_CODE",
        "sender_whitelist": ["填写发件人邮箱，如 sender@example.com"],
        "subject_keywords": ["拼接"],
        "attachment_exts": [".fasta", ".fa", ".fna", ".fas", ".fsa", ".seq", ".txt"],
        "max_attach_size_mb": 200,
        "since_days": 7,
        "download_dir": "results/email_downloads",
        "mark_seen": False,
        "on_download_cmd": None,
        "smtp_server": "smtp.163.com",
        "smtp_port": 465,
        "smtp_account": "service@example.com",
        "smtp_auth_code_env": "YS_MAIL_SMTP_AUTH_CODE",
        "smtp_display_name": "NCBI Bio-Station 注释服务",
        "reply_to": "service@example.com",
        "send_dir": "results/email_sends",
        "report_company": "",
        "report_no_prefix": "ANNO",
    }
    target.write_text(json.dumps(example, ensure_ascii=False, indent=2), encoding="utf-8")
    return target
