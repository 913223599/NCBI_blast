# -*- coding: utf-8 -*-
"""
应用品牌图标资产与桌面端/Web 配置完整性离线测试
"""
from pathlib import Path
import pytest
from PIL import Image

pytestmark = pytest.mark.offline

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_brand_svg_icons_exist_and_legacy_vite_removed():
    favicon = PROJECT_ROOT / "src" / "web-next" / "public" / "favicon.svg"
    logo = PROJECT_ROOT / "src" / "web-next" / "src" / "assets" / "logo.svg"
    index_html = PROJECT_ROOT / "src" / "web-next" / "index.html"
    legacy_vite = PROJECT_ROOT / "src" / "web-next" / "public" / "vite.svg"
    legacy_vue = PROJECT_ROOT / "src" / "web-next" / "src" / "assets" / "vue.svg"

    assert favicon.is_file(), "缺少 web-next public/favicon.svg"
    assert logo.is_file(), "缺少 web-next src/assets/logo.svg"
    assert not legacy_vite.exists(), "应删除脚手架遗留 vite.svg"
    assert not legacy_vue.exists(), "应删除脚手架遗留 vue.svg"

    favicon_text = favicon.read_text(encoding="utf-8")
    assert "<svg" in favicon_text and "viewBox" in favicon_text

    html_text = index_html.read_text(encoding="utf-8")
    assert "/favicon.svg" in html_text
    assert "/vite.svg" not in html_text
    assert "<title>NCBI Bio-Station</title>" in html_text


def test_electron_png_and_ico_assets_valid():
    png_path = PROJECT_ROOT / "electron-shell" / "assets" / "icon.png"
    ico_path = PROJECT_ROOT / "electron-shell" / "assets" / "icon.ico"

    assert png_path.is_file(), "缺少 electron-shell/assets/icon.png"
    assert ico_path.is_file(), "缺少 electron-shell/assets/icon.ico"

    with Image.open(png_path) as img_png:
        assert img_png.format == "PNG"
        assert img_png.mode == "RGBA"
        assert img_png.size == (512, 512)

    with Image.open(ico_path) as img_ico:
        assert img_ico.format == "ICO"
        sizes = set(img_ico.info.get("sizes") or set())
        assert (16, 16) in sizes
        assert (32, 32) in sizes
        assert (48, 48) in sizes
        assert (256, 256) in sizes


def test_electron_shell_references_app_icon():
    main_js = (PROJECT_ROOT / "electron-shell" / "main.js").read_text(encoding="utf-8")
    builder_cfg = (PROJECT_ROOT / "electron-shell" / "electron-builder.config.js").read_text(encoding="utf-8")

    assert "icon.ico" in main_js
    assert "icon.png" in main_js
    assert "windowOptions.icon" in main_js
    assert "assets/icon.ico" in builder_cfg
    assert "assets/icon.png" in builder_cfg
