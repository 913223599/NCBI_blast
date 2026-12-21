# -*- coding: utf-8 -*-
"""
Biobank 在线文档连接器插件体系、密钥隔离、ETL 同步引擎与路由离线测试。
"""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import zipfile
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = pytest.mark.offline


class _FakeHTTPResponse:
    """模拟 urllib HTTP 响应上下文管理器。"""

    def __init__(self, payload: Any, status: int = 200, headers: Dict[str, str] | None = None) -> None:
        if isinstance(payload, (bytes, bytearray)):
            self._data = bytes(payload)
        elif isinstance(payload, str):
            self._data = payload.encode("utf-8")
        else:
            self._data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.status = status
        self.headers = headers or {}
        self._offset = 0

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            chunk = self._data[self._offset :]
            self._offset = len(self._data)
            return chunk
        chunk = self._data[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _build_plugin_zip_bytes(
    plugin_id: str = "demo_custom_doc",
    *,
    include_bad_member: bool = False,
) -> bytes:
    """在内存中构造外部插件 ZIP 包字节流。"""
    buf = io.BytesIO()
    manifest = {
        "plugin_id": plugin_id,
        "name": "Demo Custom Connector",
        "version": "1.0.0",
        "description": "Offline test custom connector",
        "category": "document",
        "auth_type": "none",
        "entrypoint": "connector.py:DemoCustomConnector",
        "optional_dependencies": ["openpyxl"],
        "config_schema": [
            {
                "key": "prefix",
                "label": "Prefix",
                "field_type": "text",
                "required": False,
                "default": "DEMO",
            }
        ],
    }
    connector_code = (
        "from typing import Any, Dict, List, Optional\n"
        "from src.backend.services.biobank.connectors.base import (\n"
        "    BaseDocConnector, ConnectionTestResult, ConnectorManifest, SheetMeta, TabularDataset\n"
        ")\n\n"
        "class DemoCustomConnector(BaseDocConnector):\n"
        "    @property\n"
        "    def manifest(self) -> ConnectorManifest:\n"
        "        return ConnectorManifest(\n"
        f"            plugin_id={plugin_id!r},\n"
        "            name='Demo Custom Connector',\n"
        "            version='1.0.0',\n"
        "            source_kind='local_zip',\n"
        "        )\n"
        "    def test_connection(self, config: Dict[str, Any], secrets: Dict[str, str]) -> ConnectionTestResult:\n"
        "        return ConnectionTestResult(ok=True, message='custom ok')\n"
        "    def list_sheets(self, config: Dict[str, Any], secrets: Dict[str, str]) -> List[SheetMeta]:\n"
        "        return [SheetMeta(sheet_id='s1', title='Sheet 1', row_count=1, col_count=2)]\n"
        "    def fetch_sheet(self, config: Dict[str, Any], secrets: Dict[str, str], sheet_id: Optional[str] = None, **kwargs: Any) -> TabularDataset:\n"
        "        prefix = config.get('prefix', 'DEMO')\n"
        "        return TabularDataset(headers=['Phage', 'HostA'], rows=[[f'{prefix}_P1', 'CL']], source_label='custom')\n"
    )
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        zf.writestr("connector.py", connector_code)
        if include_bad_member:
            zf.writestr("../escape.txt", "bad")
    return buf.getvalue()


def test_biobank_secret_store_lifecycle_and_masking(tmp_path: Path) -> None:
    from src.backend.services.biobank.secret_store import BiobankSecretStore

    secret_file = tmp_path / "storage" / ".biobank_secrets.json"
    store = BiobankSecretStore(store_path=secret_file)

    store.set_secrets("conn_1", {"app_secret": "sec_1234567890xy", "short": "abcd"})
    assert secret_file.is_file()

    plain = store.get_secrets("conn_1")
    assert plain["app_secret"] == "sec_1234567890xy"
    assert plain["short"] == "abcd"

    masked = store.get_masked_secrets("conn_1")
    assert masked["app_secret"].startswith("se")
    assert masked["app_secret"].endswith("xy")
    assert "1234567890" not in masked["app_secret"]
    assert masked["short"] == "****"

    # 合并更新与空值清除
    store.set_secrets("conn_1", {"access_token": "tok_abcdef99", "short": ""}, merge=True)
    updated = store.get_secrets("conn_1")
    assert updated["app_secret"] == "sec_1234567890xy"
    assert updated["access_token"] == "tok_abcdef99"
    assert "short" not in updated

    assert store.delete_secrets("conn_1") is True
    assert store.get_secrets("conn_1") == {}
    assert store.delete_secrets("conn_1") is False


def test_local_file_sync_connector_csv_tsv_json_dir_and_xlsx(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.local_file_sync import LocalFileSyncConnector

    conn = LocalFileSyncConnector()
    assert conn.manifest.plugin_id == "local_file_sync"

    csv_file = tmp_path / "strains.csv"
    csv_file.write_text("sample_code,name,species\nEC-01,Strain A,E. coli\n", encoding="utf-8-sig")

    tsv_file = tmp_path / "assays.tsv"
    tsv_file.write_text("Phage\tHost1\tHost2\np1\tCL\t-\n", encoding="utf-8")

    json_file = tmp_path / "records.json"
    json_file.write_text(
        json.dumps([{"name": "PhageX", "species": "Phage", "sample_code": "PH-01"}], ensure_ascii=False),
        encoding="utf-8",
    )

    # 目录模式发现多文件
    res = conn.test_connection({"path": str(tmp_path)}, {})
    assert res.ok is True
    sheets = conn.list_sheets({"path": str(tmp_path)}, {})
    sheet_ids = {s.sheet_id for s in sheets}
    assert {"strains.csv", "assays.tsv", "records.json"} <= sheet_ids

    ds_csv = conn.fetch_sheet({"path": str(tmp_path)}, {}, sheet_id="strains.csv")
    assert ds_csv.headers == ["sample_code", "name", "species"]
    assert ds_csv.rows == [["EC-01", "Strain A", "E. coli"]]

    ds_tsv = conn.fetch_sheet({"path": str(tsv_file)}, {})
    assert ds_tsv.headers == ["Phage", "Host1", "Host2"]
    assert ds_tsv.rows == [["p1", "CL", "-"]]

    ds_json = conn.fetch_sheet({"path": str(json_file)}, {})
    assert ds_json.headers == ["name", "species", "sample_code"]
    assert ds_json.rows == [["PhageX", "Phage", "PH-01"]]

    # XLSX 测试（兼容 CI 无 openpyxl 环境）
    xlsx_file = tmp_path / "demo.xlsx"
    try:
        import openpyxl  # type: ignore[import-untyped]
    except ImportError:
        xlsx_file.write_bytes(b"placeholder")
        with pytest.raises(zipfile.BadZipFile):
            conn.fetch_sheet({"path": str(xlsx_file)}, {})
        # 无 openpyxl 时应通过纯 stdlib XML 降级解析合法 .xlsx 工作簿
        with zipfile.ZipFile(xlsx_file, "w") as zf:
            zf.writestr(
                "xl/workbook.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="HostRange" sheetId="1" r:id="rId1"/></sheets>'
                    "</workbook>"
                ),
            )
            zf.writestr(
                "xl/_rels/workbook.xml.rels",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                    "</Relationships>"
                ),
            )
            zf.writestr(
                "xl/sharedStrings.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">'
                    "<si><t>Phage</t></si>"
                    "<si><t>HostA</t></si>"
                    "<si><t>P1</t></si>"
                    "<si><t>+++</t></si>"
                    "</sst>"
                ),
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    "<sheetData>"
                    '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                    '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
                    "</sheetData>"
                    "</worksheet>"
                ),
            )
        xlsx_sheets = conn.list_sheets({"path": str(xlsx_file)}, {})
        assert any(s.sheet_id == "HostRange" for s in xlsx_sheets)
        ds_xlsx = conn.fetch_sheet({"path": str(xlsx_file)}, {}, sheet_id="HostRange")
        assert ds_xlsx.headers == ["Phage", "HostA"]
        assert ds_xlsx.rows == [["P1", "+++"]]
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "HostRange"
        ws.append(["Phage", "HostA"])
        ws.append(["P1", "+++"])
        wb.save(xlsx_file)
        wb.close()

        xlsx_sheets = conn.list_sheets({"path": str(xlsx_file)}, {})
        assert any(s.sheet_id == "HostRange" for s in xlsx_sheets)
        ds_xlsx = conn.fetch_sheet({"path": str(xlsx_file)}, {}, sheet_id="HostRange")
        assert ds_xlsx.headers == ["Phage", "HostA"]
        assert ds_xlsx.rows == [["P1", "+++"]]


def test_clipboard_tabular_connector_formats_and_empty_state() -> None:
    from src.backend.services.biobank.connectors.clipboard_tabular import ClipboardTabularConnector

    conn = ClipboardTabularConnector()
    assert conn.manifest.plugin_id == "clipboard_tabular"

    empty_ds = conn.fetch_sheet({}, {})
    assert empty_ds.headers == []
    assert empty_ds.rows == []

    tsv_text = "Phage\tEC1\tEC2\nP1\tCL\t+\nP2\t-\t+++\n"
    ds_tsv = conn.fetch_sheet({"delimiter": "auto"}, {}, raw_text=tsv_text)
    assert ds_tsv.headers == ["Phage", "EC1", "EC2"]
    assert len(ds_tsv.rows) == 2

    md_text = "| Phage | EC1 | EC2 |\n| :--- | :---: | ---: |\n| P1 | CL | - |\n"
    ds_md = conn.fetch_sheet({"delimiter": "auto", "source_doc_url": "https://docs.qq.com/sheet/abc"}, {}, raw_text=md_text)
    assert ds_md.headers == ["Phage", "EC1", "EC2"]
    assert ds_md.rows == [["P1", "CL", "-"]]
    assert ds_md.source_url == "https://docs.qq.com/sheet/abc"


def test_tencent_docs_connector_oauth_sheets_and_error_guards() -> None:
    from src.backend.services.biobank.connectors.tencent_docs import TencentDocsConnector

    conn = TencentDocsConnector()
    assert conn.manifest.plugin_id == "tencent_docs_openapi"

    auth_url = conn.build_auth_url(
        {"client_id": "cid_123", "redirect_uri": "http://127.0.0.1:8765/callback"},
        state="st_1",
    )
    assert "client_id=cid_123" in auth_url
    assert "state=st_1" in auth_url

    # 拒绝 file:// 协议
    with pytest.raises(ValueError, match="不允许的 URL 协议"):
        conn.build_auth_url({"client_id": "cid", "oauth_authorize_url": "file:///etc/passwd"})

    cfg = {
        "client_id": "cid_123",
        "redirect_uri": "http://127.0.0.1:8765/callback",
        "file_id": "file_xyz",
        "doc_type": "sheet",
        "api_base_url": "https://docs.qq.com/openapi",
        "oauth_token_url": "https://docs.qq.com/oauth/v2/token",
    }

    with patch("src.backend.services.biobank.connectors.tencent_docs.safe_urlopen") as mock_open:
        mock_open.side_effect = [
            _FakeHTTPResponse({"access_token": "tok_new", "refresh_token": "ref_new", "open_id": "oid_1"}),
            _FakeHTTPResponse({"data": {"sheets": [{"sheet_id": "s1", "title": "Main", "row_count": 3, "col_count": 2}]}}),
            _FakeHTTPResponse({"data": {"values": [["Phage", "Host1"], ["P1", "CL"]]}}),
        ]
        tokens = conn.exchange_oauth_code(cfg, {"client_secret": "sec_1"}, "code_abc")
        assert tokens["access_token"] == "tok_new"

        sheets = conn.list_sheets(cfg, tokens)
        assert len(sheets) == 1
        assert sheets[0].sheet_id == "s1"

        ds = conn.fetch_sheet(cfg, tokens, sheet_id="s1")
        assert ds.headers == ["Phage", "Host1"]
        assert ds.rows == [["P1", "CL"]]

    # 401 结构化错误提示
    import urllib.error

    err_401 = urllib.error.HTTPError("https://docs.qq.com/openapi", 401, "Unauthorized", {}, None)  # type: ignore[arg-type]
    with patch("src.backend.services.biobank.connectors.tencent_docs.safe_urlopen", side_effect=err_401):
        with pytest.raises(PermissionError, match="401"):
            conn.list_sheets(cfg, {"access_token": "expired"})


def test_feishu_bitable_connector_pagination_and_flatten() -> None:
    from src.backend.services.biobank.connectors.feishu_bitable import FeishuBitableConnector

    conn = FeishuBitableConnector()
    assert conn.manifest.plugin_id == "feishu_bitable"

    cfg = {
        "app_id": "cli_abc",
        "app_token": "bascnXYZ",
        "doc_mode": "bitable",
        "api_base_url": "https://open.feishu.cn/open-apis",
    }
    secrets = {"app_secret": "sec_feishu"}

    with patch("src.backend.services.biobank.connectors.feishu_bitable.safe_urlopen") as mock_open:
        mock_open.side_effect = [
            # test_connection -> list_sheets -> token + tables
            _FakeHTTPResponse({"code": 0, "tenant_access_token": "t_tok_1"}),
            _FakeHTTPResponse({"code": 0, "data": {"items": [{"table_id": "tbl1", "name": "HostRange"}]}}),
            # fetch_sheet -> token + page1 + page2
            _FakeHTTPResponse({"code": 0, "tenant_access_token": "t_tok_2"}),
            _FakeHTTPResponse(
                {
                    "code": 0,
                    "data": {
                        "has_more": True,
                        "page_token": "p2",
                        "items": [
                            {
                                "record_id": "rec1",
                                "fields": {
                                    "Phage": [{"text": "PhageA"}],
                                    "Host": "E. coli 1",
                                    "Tags": ["lytic", "T4-like"],
                                },
                            }
                        ],
                    },
                }
            ),
            _FakeHTTPResponse(
                {
                    "code": 0,
                    "data": {
                        "has_more": False,
                        "items": [
                            {
                                "record_id": "rec2",
                                "fields": {
                                    "Phage": "PhageB",
                                    "Host": {"name": "E. coli 2"},
                                    "Tags": [],
                                },
                            }
                        ],
                    },
                }
            ),
        ]

        test_res = conn.test_connection(cfg, secrets)
        assert test_res.ok is True

        ds = conn.fetch_sheet(cfg, secrets, sheet_id="tbl1")
        assert ds.headers == ["Phage", "Host", "Tags"]
        assert ds.rows == [
            ["PhageA", "E. coli 1", "lytic, T4-like"],
            ["PhageB", "E. coli 2", ""],
        ]


def test_plugin_manager_zip_remote_sha256_toggle_uninstall_and_deps(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager

    db_path = tmp_path / "strain.db"
    plugins_dir = tmp_path / "plugins"
    mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=plugins_dir)

    plugins = mgr.list_plugins()
    builtin_ids = {p["plugin_id"] for p in plugins}
    assert {"local_file_sync", "clipboard_tabular", "tencent_docs_openapi", "feishu_bitable"} <= builtin_ids

    # 启停持久化
    mgr.toggle_plugin("clipboard_tabular", False)
    with pytest.raises(PermissionError):
        mgr.get_connector_instance("clipboard_tabular")
    mgr.toggle_plugin("clipboard_tabular", True)
    assert mgr.get_connector_instance("clipboard_tabular").manifest.plugin_id == "clipboard_tabular"

    # 拦截 Zip-Slip
    bad_zip = _build_plugin_zip_bytes("bad_zip_plugin", include_bad_member=True)
    with pytest.raises(ValueError, match="路径穿越"):
        mgr.install_local_zip(bad_zip)

    # 正常本地安装，默认 disabled
    good_zip = _build_plugin_zip_bytes("demo_custom_doc")
    installed = mgr.install_local_zip(good_zip)
    assert installed["plugin_id"] == "demo_custom_doc"
    assert installed["enabled"] is False
    assert (plugins_dir / "demo_custom_doc" / "manifest.json").is_file()

    mgr.toggle_plugin("demo_custom_doc", True)
    custom_inst = mgr.get_connector_instance("demo_custom_doc")
    assert custom_inst.fetch_sheet({"prefix": "LAB"}, {}).rows == [["LAB_P1", "CL"]]

    # 内置不可卸载，外部可卸载
    with pytest.raises(ValueError, match="内置"):
        mgr.uninstall_plugin("local_file_sync")
    assert mgr.uninstall_plugin("demo_custom_doc") is True
    assert not (plugins_dir / "demo_custom_doc").exists()

    # 远程插件 SHA-256 校验（只允许 https://）
    with pytest.raises(ValueError, match="不允许的 URL 协议"):
        mgr.fetch_remote_catalog("http://insecure.example.com/catalog.json")

    remote_zip = _build_plugin_zip_bytes("remote_demo_doc")
    valid_sha = hashlib.sha256(remote_zip).hexdigest()
    bad_sha = "0" * 64

    catalog_bad = {
        "plugins": [
            {
                "plugin_id": "remote_demo_doc",
                "name": "Remote Demo",
                "version": "1.0.0",
                "download_url": "https://plugins.example.org/remote_demo_doc.zip",
                "sha256": bad_sha,
            }
        ]
    }
    with patch("src.backend.services.biobank.connectors.plugin_manager.safe_urlopen") as mock_open:
        mock_open.side_effect = [
            _FakeHTTPResponse(catalog_bad),
            _FakeHTTPResponse(remote_zip),
        ]
        with pytest.raises(ValueError, match="SHA-256"):
            mgr.install_remote_plugin("https://plugins.example.org/catalog.json", "remote_demo_doc")
    assert not (plugins_dir / "remote_demo_doc").exists()

    catalog_ok = {
        "plugins": [
            {
                "plugin_id": "remote_demo_doc",
                "name": "Remote Demo",
                "version": "1.0.0",
                "download_url": "https://plugins.example.org/remote_demo_doc.zip",
                "sha256": valid_sha,
            }
        ]
    }
    with patch("src.backend.services.biobank.connectors.plugin_manager.safe_urlopen") as mock_open:
        mock_open.side_effect = [
            _FakeHTTPResponse(catalog_ok),
            _FakeHTTPResponse(remote_zip),
        ]
        res_remote = mgr.install_remote_plugin("https://plugins.example.org/catalog.json", "remote_demo_doc")
    assert res_remote["source_kind"] == "remote_url"
    assert (plugins_dir / "remote_demo_doc" / "manifest.json").is_file()

    # 依赖安装白名单与安全参数校验
    with patch("src.backend.services.biobank.connectors.plugin_manager.shutil.which", return_value="uv"), patch(
        "src.backend.services.biobank.connectors.plugin_manager.subprocess.run"
    ) as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="installed", stderr="")
        dep_res = mgr.install_plugin_dependencies("remote_demo_doc")
        assert dep_res["ok"] is True
        args, kwargs = mock_run.call_args
        assert args[0][:3] == ["uv", "pip", "install"]
        assert "openpyxl" in args[0]
        assert kwargs.get("shell") is not True
        assert kwargs.get("timeout") == 120
        assert kwargs.get("encoding") == "utf-8"


def test_sync_pipeline_strains_and_wide_matrix_and_conflict_strategies(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    secret_store = BiobankSecretStore(tmp_path / ".biobank_secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )

    # 1. 创建含敏感密钥的连接器，确认密钥剥离至 secret_store
    created = pipeline.create_connector(
        {
            "plugin_id": "feishu_bitable",
            "name": "Lab Feishu",
            "target_type": "matching_assays",
            "config": {
                "app_id": "cli_123",
                "app_secret": "very_secret_feishu_key",
                "app_token": "bascn111",
            },
        }
    )
    cid = created["id"]
    assert "app_secret" not in created["config"]
    assert "very_secret_feishu_key" not in json.dumps(created)
    assert created["masked_secrets"]["app_secret"].endswith("ey")
    assert secret_store.get_secrets(cid)["app_secret"] == "very_secret_feishu_key"

    # 2. 菌株记录同步 + 3种冲突策略
    csv_strains = tmp_path / "strains.csv"
    csv_strains.write_text(
        "sample_code,name,species,strain,sample_type\n"
        "EC-001,EcStrain1,Escherichia coli,K12,BACTERIA\n"
        "PH-001,PhageAlpha,Phage,T4-like,PHAGE\n",
        encoding="utf-8",
    )
    strain_conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "Local Strains",
            "target_type": "strain_records",
            "config": {"path": str(csv_strains)},
        }
    )
    prev_strain = pipeline.preview_sync(strain_conn["id"])
    assert prev_strain["counts"]["new"] == 2
    commit1 = pipeline.commit_sync(strain_conn["id"])
    assert commit1["inserted_count"] == 2
    assert (tmp_path / "snapshots").exists()

    # 更新源 CSV 并测试 keep_local vs overwrite_remote
    csv_strains.write_text(
        "sample_code,name,species,strain,sample_type\n"
        "EC-001,EcStrain1,Escherichia coli,MG1655,BACTERIA\n"
        "EC-002,EcStrain2,Escherichia coli,BL21,BACTERIA\n",
        encoding="utf-8",
    )
    commit_keep = pipeline.commit_sync(strain_conn["id"], conflict_strategy="keep_local")
    assert commit_keep["inserted_count"] == 1
    assert commit_keep["conflict_count"] == 1

    conn_sql = sqlite3.connect(db_path)
    conn_sql.row_factory = sqlite3.Row
    row_ec1 = conn_sql.execute("SELECT strain FROM records WHERE sample_code='EC-001'").fetchone()
    assert row_ec1["strain"] == "K12"

    commit_over = pipeline.commit_sync(strain_conn["id"], conflict_strategy="overwrite_remote")
    assert commit_over["updated_count"] == 2
    row_ec1_after = conn_sql.execute("SELECT strain FROM records WHERE sample_code='EC-001'").fetchone()
    assert row_ec1_after["strain"] == "MG1655"
    conn_sql.close()

    # 3. 宽表矩阵 (wide_matrix) 自动展平到 phage_host_assays
    clip_conn = pipeline.create_connector(
        {
            "plugin_id": "clipboard_tabular",
            "name": "Spot Matrix",
            "target_type": "matching_assays",
            "config": {"delimiter": "auto"},
        }
    )
    matrix_tsv = "Phage\tEcStrain1\tEcStrain2\nPhageAlpha\tCL\t+++\nPhageBeta\t-\t±\n"
    prev_matrix = pipeline.preview_sync(
        clip_conn["id"],
        layout_mode="wide_matrix",
        panel_id="panel_demo",
        raw_text=matrix_tsv,
    )
    assert prev_matrix["total_rows"] == 4
    assert prev_matrix["counts"]["new"] == 4

    commit_matrix = pipeline.commit_sync(
        clip_conn["id"],
        layout_mode="wide_matrix",
        panel_id="panel_demo",
        raw_text=matrix_tsv,
    )
    assert commit_matrix["inserted_count"] == 4

    # append_only 再次提交同一矩阵应追加 4 条
    commit_append = pipeline.commit_sync(
        clip_conn["id"],
        layout_mode="wide_matrix",
        panel_id="panel_demo",
        conflict_strategy="append_only",
        raw_text=matrix_tsv,
    )
    assert commit_append["inserted_count"] == 4

    runs = pipeline.list_sync_runs(clip_conn["id"])
    assert len(runs) == 2
    snap = pipeline.get_sync_run_snapshot(runs[0]["id"])
    assert snap is not None
    assert len(snap["normalized_rows"]) == 4


def test_biobank_connectors_fastapi_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import biobank_connectors as bc_route
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    secret_store = BiobankSecretStore(tmp_path / ".biobank_secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )

    monkeypatch.setattr(bc_route, "_get_plugin_manager", lambda: plugin_mgr)
    monkeypatch.setattr(bc_route, "_get_sync_pipeline", lambda: pipeline)

    app = FastAPI()
    app.include_router(bc_route.router)
    client = TestClient(app)

    resp_plugins = client.get("/api/biobank/plugins")
    assert resp_plugins.status_code == 200
    assert any(p["plugin_id"] == "clipboard_tabular" for p in resp_plugins.json()["plugins"])

    resp_toggle = client.post("/api/biobank/plugins/clipboard_tabular/toggle", json={"enabled": True})
    assert resp_toggle.status_code == 200

    resp_create = client.post(
        "/api/biobank/connectors",
        json={
            "plugin_id": "clipboard_tabular",
            "name": "Route Clipboard",
            "target_type": "matching_assays",
            "config": {"delimiter": "auto", "cached_text": "Phage\tHostX\nP9\t++\n"},
        },
    )
    assert resp_create.status_code == 200
    connector_id = resp_create.json()["connector"]["id"]

    resp_test = client.post(f"/api/biobank/connectors/{connector_id}/test")
    assert resp_test.status_code == 200
    assert resp_test.json()["ok"] is True

    resp_sheets = client.post(f"/api/biobank/connectors/{connector_id}/sheets")
    assert resp_sheets.status_code == 200
    assert len(resp_sheets.json()["sheets"]) == 1

    resp_prev = client.post(
        "/api/biobank/sync/preview",
        json={"connector_id": connector_id, "layout_mode": "wide_matrix", "panel_id": "p_api"},
    )
    assert resp_prev.status_code == 200
    assert resp_prev.json()["total_rows"] == 1

    resp_commit = client.post(
        "/api/biobank/sync/commit",
        json={"connector_id": connector_id, "layout_mode": "wide_matrix", "panel_id": "p_api"},
    )
    assert resp_commit.status_code == 200
    run_id = resp_commit.json()["run"]["id"]

    resp_runs = client.get("/api/biobank/sync/runs", params={"connector_id": connector_id})
    assert resp_runs.status_code == 200
    assert len(resp_runs.json()["runs"]) == 1

    resp_snap = client.get(f"/api/biobank/sync/runs/{run_id}/snapshot")
    assert resp_snap.status_code == 200
    assert len(resp_snap.json()["snapshot"]["normalized_rows"]) == 1

    resp_del = client.delete(f"/api/biobank/connectors/{connector_id}")
    assert resp_del.status_code == 200


def test_parse_online_doc_url_variants() -> None:
    from src.backend.services.biobank.connectors.url_parser import parse_online_doc_url

    # 1. 腾讯文档企业版在线表格
    ent = parse_online_doc_url("https://saas.docs.qq.com/sheet/DExampleSheetId0001?tab=BB08J2")
    assert ent["provider"] == "tencent_docs"
    assert ent["is_enterprise"] is True
    assert ent["doc_type"] == "sheet"
    assert ent["file_id"] == "DExampleSheetId0001"
    assert ent["sheet_id"] == "BB08J2"
    assert ent["recommended_plugin_id"] == "tencent_docs_browser"
    assert ent["suggested_config"]["file_id"] == "DExampleSheetId0001"

    # 2. 腾讯文档个人版智能表格
    smart = parse_online_doc_url("https://docs.qq.com/smartsheet/D12345678")
    assert smart["provider"] == "tencent_docs"
    assert smart["is_enterprise"] is False
    assert smart["doc_type"] == "smartsheet"
    assert smart["file_id"] == "D12345678"

    # 3. 飞书多维表格
    feishu = parse_online_doc_url("https://myorg.feishu.cn/base/appToken9988?table=tblXY12&view=vew01")
    assert feishu["provider"] == "feishu"
    assert feishu["doc_type"] == "bitable"
    assert feishu["file_id"] == "appToken9988"
    assert feishu["table_id"] == "tblXY12"
    assert feishu["recommended_plugin_id"] == "feishu_bitable"
    assert feishu["suggested_config"]["app_token"] == "appToken9988"
    assert feishu["suggested_config"]["table_id"] == "tblXY12"

    # 4. 非法协议拒绝
    with pytest.raises(ValueError):
        parse_online_doc_url("file:///etc/passwd")


def test_tencent_docs_schema_advanced_flags_and_browser_connector(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.base import ConfigFieldSchema
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs import TencentDocsConnector
    from src.backend.services.biobank.connectors.tencent_docs_browser import (
        TencentDocsBrowserConnector,
        parse_xlsx_workbook_sheets,
    )

    default_field = ConfigFieldSchema(key="sample", label="示例")
    assert default_field.advanced is False

    openapi = TencentDocsConnector()
    adv_keys = {f.key for f in openapi.manifest.config_schema if f.advanced}
    assert {"redirect_uri", "oauth_authorize_url", "oauth_token_url", "api_base_url", "access_token", "refresh_token", "open_id"}.issubset(adv_keys)

    mgr = ConnectorPluginManager(db_path=tmp_path / "strain.db", plugins_dir=tmp_path / "plugins")
    plugin_ids = {p["plugin_id"] for p in mgr.list_plugins()}
    assert "tencent_docs_browser" in plugin_ids

    browser_conn = TencentDocsBrowserConnector(profiles_root=tmp_path / "browser_profiles")
    test_res = browser_conn.test_connection(
        {"doc_url": "https://saas.docs.qq.com/sheet/DExampleSheetId0001", "profile_name": "lab_test"},
        {},
    )
    assert test_res.ok is False
    assert test_res.details.get("needs_browser_login") is True
    with pytest.raises(PermissionError):
        browser_conn.fetch_sheet(
            {"doc_url": "https://saas.docs.qq.com/sheet/DExampleSheetId0001", "profile_name": "lab_test"},
            {},
            sheet_id="default",
            raw_text=None,
        )

    # 模拟 openpyxl 解析（不依赖 CI 环境安装 openpyxl）
    fake_ws = MagicMock()
    fake_ws.title = "菌株入库表"
    fake_ws.iter_rows.return_value = [
        ("菌株编号", "菌株名称", "保存位置"),
        ("ST001", "大肠杆菌", "A1-1"),
        ("ST002", "铜绿假单胞菌", "A1-2"),
    ]
    fake_wb = MagicMock()
    fake_wb.sheetnames = ["菌株入库表"]
    fake_wb.__getitem__.return_value = fake_ws
    fake_openpyxl = MagicMock()
    fake_openpyxl.load_workbook.return_value = fake_wb

    xlsx_path = tmp_path / "mock.xlsx"
    xlsx_path.write_bytes(b"PK\x03\x04mock")
    with patch.dict("sys.modules", {"openpyxl": fake_openpyxl}):
        sheets = parse_xlsx_workbook_sheets(xlsx_path, source_url="https://saas.docs.qq.com/sheet/DExampleSheetId0001")
    assert len(sheets) == 1
    meta, dataset = sheets[0]
    assert meta.title == "菌株入库表"
    assert meta.row_count == 2
    assert dataset.headers == ["菌株编号", "菌株名称", "保存位置"]
    assert dataset.rows[0] == ["ST001", "大肠杆菌", "A1-1"]


def test_biobank_oauth_callback_and_parse_url_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import biobank_connectors as bc_route
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    secret_store = BiobankSecretStore(tmp_path / ".biobank_secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )

    monkeypatch.setattr(bc_route, "_get_plugin_manager", lambda: plugin_mgr)
    monkeypatch.setattr(bc_route, "_get_sync_pipeline", lambda: pipeline)

    app = FastAPI()
    app.include_router(bc_route.router)
    client = TestClient(app)

    # 1. OAuth2 回调页面 + XSS 转义校验
    resp_cb = client.get("/api/biobank/oauth/callback", params={"code": "AUTH_CODE_123", "state": "<script>alert(1)</script>"})
    assert resp_cb.status_code == 200
    assert "AUTH_CODE_123" in resp_cb.text
    assert "<script>alert(1)</script>" not in resp_cb.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp_cb.text

    # 2. 智能 URL 解析接口
    resp_parse = client.post(
        "/api/biobank/connectors/parse-url",
        json={"url": "https://saas.docs.qq.com/sheet/DExampleSheetId0001"},
    )
    assert resp_parse.status_code == 200
    parsed = resp_parse.json()["parsed"]
    assert parsed["file_id"] == "DExampleSheetId0001"
    assert parsed["recommended_plugin_id"] == "tencent_docs_browser"

    resp_bad_url = client.post("/api/biobank/connectors/parse-url", json={"url": "ftp://invalid.local/file"})
    assert resp_bad_url.status_code == 400

    # 3. 浏览器连接器实例创建、状态查询与登录接口（mock 触发）
    resp_conn = client.post(
        "/api/biobank/connectors",
        json={
            "plugin_id": "tencent_docs_browser",
            "name": "企业版菌株入库表",
            "target_type": "strain_records",
            "config": {"doc_url": "https://saas.docs.qq.com/sheet/DExampleSheetId0001", "profile_name": "default"},
        },
    )
    assert resp_conn.status_code == 200
    cid = resp_conn.json()["connector"]["id"]

    resp_status = client.get(f"/api/biobank/connectors/{cid}/browser-status")
    assert resp_status.status_code == 200
    assert "logged_in" in resp_status.json()["status"]

    with patch(
        "src.backend.services.biobank.connectors.tencent_docs_browser.TencentDocsBrowserConnector.launch_interactive_login",
        return_value={"ok": True, "logged_in": True, "message": "扫码登录成功"},
    ):
        resp_login = client.post(f"/api/biobank/connectors/{cid}/browser-login", json={"timeout_sec": 60})
        assert resp_login.status_code == 200
        assert resp_login.json()["ok"] is True
        assert resp_login.json()["logged_in"] is True


def test_tencent_docs_browser_closed_window_graceful_and_file_id_cleanup(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.tencent_docs import _extract_clean_file_id
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector

    assert _extract_clean_file_id("https://saas.docs.qq.com/sheet/DExampleSheetId0001?tab=BB") == "DExampleSheetId0001"
    assert _extract_clean_file_id("  DExampleSheetId0001 ") == "DExampleSheetId0001"

    class _FakePage:
        url = "https://docs.qq.com/scenario/login.html"

        def is_closed(self) -> bool:
            return False

        def goto(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    class _FakeContext:
        pages = [_FakePage()]

        def cookies(self, *_args: Any, **_kwargs: Any) -> list[dict[str, str]]:
            raise RuntimeError("Target page, context or browser has been closed")

        def new_page(self) -> _FakePage:
            return _FakePage()

        def close(self) -> None:
            return None

    fake_ctx = _FakeContext()
    fake_pw = MagicMock()
    fake_pw.__enter__.return_value.chromium.launch_persistent_context.return_value = fake_ctx

    conn = TencentDocsBrowserConnector(profiles_root=tmp_path / "browser_profiles")
    with (
        patch(
            "src.backend.services.biobank.connectors.tencent_docs_browser.inspect_headless_browser",
            return_value={"chromium_complete": True, "system_fallback_browser": None},
        ),
        patch(
            "src.backend.services.biobank.connectors.tencent_docs_browser.get_launch_options",
            return_value={"headless": False, "timeout_ms": 90000, "args": ["--disable-gpu"]},
        ),
        patch.dict("sys.modules", {"playwright.sync_api": MagicMock(sync_playwright=lambda: fake_pw)}),
    ):
        res = conn.launch_interactive_login({"doc_url": "https://saas.docs.qq.com/sheet/DExampleSheetId0001"}, wait_timeout_sec=30)

    assert res["ok"] is False
    assert res["logged_in"] is False
    assert res["closed_by_user"] is True
    assert "关闭" in str(res["message"])


def test_parse_xlsx_fallback_xml_on_openpyxl_style_error(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.tencent_docs_browser import parse_xlsx_workbook_sheets

    xlsx_path = tmp_path / "style_broken.xlsx"
    with zipfile.ZipFile(xlsx_path, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="HJBV" sheetId="1" r:id="rId1"/></sheets>'
                "</workbook>"
            ),
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ),
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">'
                "<si><t>编号</t></si>"
                "<si><t>种名</t></si>"
                "<si><t>HJBV0001</t></si>"
                "<si><t>欧文斯弧菌</t></si>"
                "</sst>"
            ),
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
                '<row r="3"><c r="A3" t="inlineStr"><is><t>HJBV0002</t></is></c><c r="B3" t="inlineStr"><is><t>需钠弧菌</t></is></c></row>'
                "</sheetData>"
                "</worksheet>"
            ),
        )

    broken_openpyxl = MagicMock()
    broken_openpyxl.load_workbook.side_effect = TypeError("expected <class 'openpyxl.styles.fills.Fill'>")

    with patch.dict("sys.modules", {"openpyxl": broken_openpyxl}):
        sheets = parse_xlsx_workbook_sheets(xlsx_path, source_url="https://saas.docs.qq.com/sheet/DExampleSheetId0001")

    assert len(sheets) == 1
    meta, dataset = sheets[0]
    assert meta.title == "HJBV"
    assert meta.row_count == 2
    assert dataset.headers == ["编号", "种名"]
    assert dataset.rows == [["HJBV0001", "欧文斯弧菌"], ["HJBV0002", "需钠弧菌"]]
    # 验证 Windows 下绝不遗留文件占用句柄
    xlsx_path.unlink()
    assert not xlsx_path.exists()


def test_phage_workbook_merge_and_normalize_18_cols() -> None:
    """校验噬菌体多表合并自动剔除 Col_* 空尾列、识别 Phage 类型及 18 列字段映射。"""
    from src.backend.services.biobank.connectors.base import SheetMeta, TabularDataset
    from src.backend.services.biobank.strain_sheet_normalizer import (
        is_empty_shell_strain_record,
        merge_strain_workbook_sheets,
        normalize_strain_rows_detailed,
    )

    hjpv_headers = [
        "编号",
        "标识",
        "保存位置",
        "入库时间",
        "种名",
        "毒株来源",
        "噬菌体原始编号",
        "初始宿主菌编号",
        "最适宿主菌编号",
        "最适扩增温度",
        "最高扩增效价",
        "最适培养基条件",
        "生活习性",
        "是否验证",
        "是否测序",
        "是否有解聚环",
        "是否为基础方",
        "原编号（其他来源需填）",
        "Col_19",
        "Col_20",
        "Col_21",
    ]
    qdpa_headers = hjpv_headers[:10]

    sheets = [
        (
            SheetMeta(sheet_id="编码汇总", title="编码汇总", row_count=3, col_count=2),
            TabularDataset(
                headers=["名称", "噬菌体"],
                rows=[["弧菌属", "HJPV"], ["气单胞菌属", "QDPA"]],
                source_label="sum",
            ),
        ),
        (
            SheetMeta(sheet_id="HJPV", title="HJPV", row_count=4, col_count=len(hjpv_headers)),
            TabularDataset(
                headers=hjpv_headers,
                rows=[
                    [
                        "示例：HJPV0000",
                        "-",
                        "HJPV-AA-01~03",
                        "2026-09-10 00:00:00",
                        "副溶血弧菌噬菌体",
                        "湖北省武汉市",
                        "HP0000",
                        "HJBV0000",
                        "HJBV0000",
                        "36",
                        "850000000000",
                        "2XLBS+0.1mol CaCl",
                        "烈性/溶原",
                        "是/否",
                        "是/否",
                        "是/否",
                        "是/否",
                        "",
                        "",
                        "",
                        "",
                    ],
                    [
                        "HJPV0001",
                        "",
                        "",
                        "2026-10-23 00:00:00",
                        "",
                        "",
                        "HP001",
                        "",
                        "",
                        "",
                        "20000000000",
                        "2XLBS",
                        "烈性",
                        "是",
                        "否",
                        "是",
                        "否",
                        "",
                        "",
                        "",
                        "",
                    ],
                    [
                        "HJPV0002",
                        "-",
                        "HJPV-AA-04~06",
                        "2026-10-24",
                        "副溶血弧菌噬菌体",
                        "湖北省武汉市",
                        "HP002",
                        "HJBV0001",
                        "HJBV0005",
                        "37",
                        "1.5e11",
                        "TSB",
                        "烈性",
                        "是",
                        "是",
                        "否",
                        "是",
                        "EXT-2",
                        "",
                        "",
                        "",
                    ],
                    # 仅预铺编号和孔位、全业务字段为空的占位空行应跳过
                    ["HJPV0003", "", "HJPV-AA-07~09"] + [""] * 18,
                ],
                source_label="HJPV",
            ),
        ),
        (
            SheetMeta(sheet_id="QDPA", title="QDPA", row_count=3, col_count=len(qdpa_headers)),
            TabularDataset(
                headers=qdpa_headers,
                rows=[
                    [
                        "示例：QDPA0000",
                        "-",
                        "QDPA-AA-01~03",
                        "2026.06.01",
                        "维氏气单胞菌噬菌体",
                        "湖北省武汉市",
                        "QP00",
                        "QB00",
                        "QB00",
                        "28",
                    ],
                    [
                        "QDPA0001",
                        "P",
                        "",
                        "2026.06.29",
                        "",
                        "",
                        "QP04",
                        "QB27",
                        "",
                        "",
                    ],
                ],
                source_label="QDPA",
            ),
        ),
    ]

    merged = merge_strain_workbook_sheets(sheets)
    assert "Col_19" not in merged.headers
    assert "Col_20" not in merged.headers
    assert "Col_21" not in merged.headers
    assert len(merged.rows) == 6

    normalized, stats = normalize_strain_rows_detailed(merged)
    assert stats["skipped_example_rows"] == 2
    assert stats["skipped_blank_rows"] == 1
    assert len(normalized) == 3

    by_code = {row["sample_code"]: row for row in normalized}
    r1 = by_code["HJPV0001"]
    assert r1["sample_type"] == "Phage"
    assert r1["code_category"] == "P"
    assert r1["collection_date"] == "2026-10-23"
    assert r1["strain"] == "HP001"
    assert r1["metadata"]["phageOriginalCode"] == "HP001"
    assert r1["metadata"]["maxTiter"] == "20000000000"
    assert r1["metadata"]["optimalMedium"] == "2XLBS"
    assert r1["metadata"]["lifestyle"] == "烈性"
    assert r1["metadata"]["hasDepolymeraseHalo"] == "是"
    assert r1["metadata"]["isBaseFormula"] == "否"
    assert r1["metadata"]["genusName"] == "弧菌属"
    assert is_empty_shell_strain_record(r1) is False

    r2 = by_code["HJPV0002"]
    assert r2["sample_type"] == "Phage"
    assert r2["host"] == "HJBV0005"
    assert r2["country"] == "湖北省武汉市"
    assert r2["metadata"]["initialHostCode"] == "HJBV0001"
    assert r2["metadata"]["optimalHostCode"] == "HJBV0005"
    assert r2["metadata"]["growthTemp"] == "37"
    assert r2["metadata"]["isBaseFormula"] == "是"

    q1 = by_code["QDPA0001"]
    assert q1["sample_type"] == "Phage"
    assert q1["code_category"] == "P"
    assert q1["collection_date"] == "2026-06-29"
    assert q1["strain"] == "QP04"
    assert q1["host"] == "QB27"
    assert q1["source"] is None
    assert "optimalHostCode" not in q1["metadata"]
    assert q1["metadata"]["initialHostCode"] == "QB27"
    assert q1["metadata"]["genusName"] == "气单胞菌属"
    assert is_empty_shell_strain_record(q1) is False


def test_phage_storage_titer_column_and_no_host_polluting_source() -> None:
    """校验 19 列噬菌体表独立解析最高扩增效价与入库效价，且空毒株来源不得被初始宿主菌污染。"""
    from src.backend.services.biobank.connectors.base import TabularDataset
    from src.backend.services.biobank.preservation_allocator import (
        STANDARD_PHAGE_PRESERVATION_HEADERS,
        build_standard_row_values,
    )
    from src.backend.services.biobank.strain_sheet_normalizer import normalize_strain_rows_detailed

    assert len(STANDARD_PHAGE_PRESERVATION_HEADERS) == 19
    max_idx = STANDARD_PHAGE_PRESERVATION_HEADERS.index("最高扩增效价")
    storage_idx = STANDARD_PHAGE_PRESERVATION_HEADERS.index("入库效价")
    assert storage_idx == max_idx + 1

    ds = TabularDataset(
        headers=list(STANDARD_PHAGE_PRESERVATION_HEADERS),
        rows=[
            [
                "QDPA0001",
                "P",
                "QDPA-AA-01~03",
                "2026-06-29",
                "维氏气单胞菌噬菌体",
                "",  # 毒株来源留空
                "QP04",
                "QB27",  # 初始宿主菌编号
                "",  # 最适宿主菌编号留空
                "28",
                "3.40E+11",  # 最高扩增效价
                "1.20E+11",  # 入库效价
                "TSB",
                "烈性",
                "是",
                "否",
                "是",
                "否",
                "QP04",
            ],
        ],
        source_label="QDPA",
    )
    normalized, _stats = normalize_strain_rows_detailed(ds)
    assert len(normalized) == 1
    row = normalized[0]
    assert row["sample_type"] == "Phage"
    assert row["source"] is None
    assert row["host"] == "QB27"
    assert row["metadata"]["initialHostCode"] == "QB27"
    assert "optimalHostCode" not in row["metadata"]
    assert row["metadata"]["maxTiter"] == "3.40E+11"
    assert row["metadata"]["storageTiter"] == "1.20E+11"

    # 反向构建 19 列写回行：最高扩增效价与入库效价独立落列，不互相混淆
    built = build_standard_row_values(
        {
            "sample_code": "QDPA0001",
            "sample_type": "Phage",
            "genus_code": "QDPA",
            "source_flag": "P",
            "position": "QDPA-AA-01~03",
            "storage_date": "2026-06-29",
            "species_cn": "维氏气单胞菌噬菌体",
            "phage_original_code": "QP04",
            "initial_host_code": "QB27",
            "max_titer": "3.40E+11",
            "storage_titer": "1.20E+11",
        }
    )
    assert built[max_idx] == "3.40E+11"
    assert built[storage_idx] == "1.20E+11"
    assert built[STANDARD_PHAGE_PRESERVATION_HEADERS.index("最适宿主菌编号")] == ""


def test_merge_mixed_bacteria_and_phage_sheets_preserves_sample_types_and_columns() -> None:
    """混合工作簿同时含细菌表与噬菌体表时，细菌不得被误判为 Phage 且毒株来源/最适扩增温度不得丢失。"""
    from src.backend.services.biobank.connectors.base import SheetMeta, TabularDataset
    from src.backend.services.biobank.strain_sheet_normalizer import (
        merge_strain_workbook_sheets,
        normalize_strain_rows_detailed,
    )

    bac_headers = [
        "编号",
        "标识",
        "种名",
        "保存位置",
        "入库时间",
        "菌株来源",
        "宿主样本",
        "最适培养温度",
        "原编号（其他来源需填）",
    ]
    phage_headers = [
        "编号",
        "标识",
        "保存位置",
        "入库时间",
        "种名",
        "毒株来源",
        "噬菌体原始编号",
        "初始宿主菌编号",
        "最适宿主菌编号",
        "最适扩增温度",
        "最高扩增效价",
        "是否有解聚环",
    ]
    sheets = [
        (
            SheetMeta(sheet_id="HJBV", title="HJBV", row_count=1, col_count=len(bac_headers)),
            TabularDataset(
                headers=bac_headers,
                rows=[
                    [
                        "HJBV0001",
                        "-",
                        "溶藻弧菌 Vibrio alginolyticus",
                        "HJBV-AA-01~03",
                        "2026-09-04",
                        "福建省漳州市",
                        "对虾",
                        "28",
                        "VB-01",
                    ]
                ],
                source_label="HJBV",
            ),
        ),
        (
            SheetMeta(sheet_id="HJPV", title="HJPV", row_count=2, col_count=len(phage_headers)),
            TabularDataset(
                headers=phage_headers,
                rows=[
                    [
                        "HJPV0001",
                        "-",
                        "HJPV-AA-01~03",
                        "2026-10-23",
                        "副溶血弧菌噬菌体",
                        "近海养殖排污口水样",
                        "HP001",
                        "HJBV0001",
                        "HJBV0005",
                        "37",
                        "2e10",
                        "是",
                    ],
                    [
                        "HJPV0002",
                        "-",
                        "HJPV-AA-04~06",
                        "2026-10-24",
                        "副溶血弧菌噬菌体",
                        "广东省湛江市养殖水",
                        "HP002",
                        "HJBV0001",
                        "HJBV0006",
                        "30",
                        "1e10",
                        "否",
                    ],
                ],
                source_label="HJPV",
            ),
        ),
    ]

    merged = merge_strain_workbook_sheets(sheets)
    normalized, _ = normalize_strain_rows_detailed(merged)
    assert len(normalized) == 3

    by_code = {row["sample_code"]: row for row in normalized}
    b1 = by_code["HJBV0001"]
    assert b1["sample_type"] == "Bacteria"
    assert b1["code_category"] == "B"
    assert b1["country"] == "福建省漳州市"
    assert b1["metadata"]["growthTemp"] == "28"

    p1 = by_code["HJPV0001"]
    assert p1["sample_type"] == "Phage"
    assert p1["code_category"] == "P"
    assert p1["source"] == "近海养殖排污口水样"
    assert p1["host"] == "HJBV0005"
    assert p1["metadata"]["rawOrigin"] == "近海养殖排污口水样"
    assert p1["metadata"]["growthTemp"] == "37"
    assert p1["metadata"]["phageOriginalCode"] == "HP001"

    p2 = by_code["HJPV0002"]
    assert p2["sample_type"] == "Phage"
    assert p2["country"] == "广东省湛江市养殖水"
    assert p2["metadata"]["growthTemp"] == "30"


def test_parse_xlsx_ignores_stale_xml_dimension_truncation(tmp_path: Path) -> None:
    """即使腾讯文档导出的 .xlsx <dimension> 标签小于真实列/行范围，解析器仍须完整读取超出列与行。"""
    import zipfile
    from xml.sax.saxutils import escape

    from src.backend.services.biobank.connectors.tencent_docs_browser import (
        parse_xlsx_workbook_sheets_indexed,
    )

    headers = [
        "噬菌体编号",
        "宿主菌编号",
        "测定方法",
        "点滴等级",
        "裂解评分",
        "表型标记",
        "测定次数",
        "复测提示",
        "最近测定日期",
        "扩展指标与备注",
    ]
    data_row = ["SMPS0001", "SMBS0001", "spot", "CL", "5", "", "1", "", "2026-12-17", "第10列真实数据"]

    def _col_ref(idx: int) -> str:
        res = ""
        n = idx + 1
        while n > 0:
            n, rem = divmod(n - 1, 26)
            res = chr(65 + rem) + res
        return res

    rows_xml: list[str] = []
    for r_idx, row in enumerate((headers, data_row), start=1):
        cells = "".join(
            f'<c r="{_col_ref(c_idx)}{r_idx}" t="inlineStr"><is><t>{escape(val)}</t></is></c>'
            for c_idx, val in enumerate(row)
            if val != ""
        )
        rows_xml.append(f'<row r="{r_idx}">{cells}</row>')

    # 故意写出偏小的 <dimension ref="I2"/>（仅 9 列），模拟腾讯文档实际导出截断 Bug
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<dimension ref="I2"/>'
        f'<sheetData>{"".join(rows_xml)}</sheetData>'
        "</worksheet>"
    )
    xlsx_path = tmp_path / "stale_dimension.xlsx"
    with zipfile.ZipFile(xlsx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="SMBS-汇总" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)

    parsed = parse_xlsx_workbook_sheets_indexed(xlsx_path)
    assert len(parsed) == 1
    meta, dataset, _ = parsed[0]
    assert meta.col_count == 10
    assert dataset.headers[-1] == "扩展指标与备注"
    assert dataset.rows[0][-1] == "第10列真实数据"



