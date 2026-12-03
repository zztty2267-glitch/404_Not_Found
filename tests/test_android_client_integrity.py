"""Android 原生客户端工程完整性、XML 资源引用闭合与跨语言协议一致性测试。"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import re
import socket
import sys
from urllib.parse import parse_qs, urlparse
import xml.etree.ElementTree as ET

ROOT_DIR = Path(__file__).resolve().parent.parent
ANDROID_DIR = ROOT_DIR / "android_client"
RES_DIR = ANDROID_DIR / "app" / "src" / "main" / "res"
KOTLIN_SRC_DIR = ANDROID_DIR / "app" / "src" / "main" / "java" / "com" / "convenientbox" / "airmouse"
KOTLIN_TEST_DIR = ANDROID_DIR / "app" / "src" / "test" / "java" / "com" / "convenientbox" / "airmouse"
PYTHON_DIR = ROOT_DIR / "python"

if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

import air_mouse_engine  # noqa: E402
import air_mouse_server  # noqa: E402
import win_input  # noqa: E402


def _snake_to_camel(name: str) -> str:
    parts = name.split("_")
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def test_android_xml_syntax_and_resource_closure() -> None:
    """校验所有 Android XML 文件语法正确，且资源引用 (@color/@string/@style/@drawable/@mipmap/@xml) 全闭合。"""
    manifest = ANDROID_DIR / "app" / "src" / "main" / "AndroidManifest.xml"
    assert manifest.is_file()

    xml_files = [manifest, *sorted(RES_DIR.rglob("*.xml"))]
    assert len(xml_files) >= 15

    defined_colors: set[str] = set()
    defined_strings: set[str] = set()
    defined_styles: set[str] = set()
    defined_drawables = {p.stem for p in (RES_DIR / "drawable").glob("*.xml")}
    defined_mipmaps = {p.stem for p in (RES_DIR / "mipmap-anydpi-v26").glob("*.xml")}
    defined_xmls = {p.stem for p in (RES_DIR / "xml").glob("*.xml")}

    # 1. 解析全部 XML 并收集 values 定义
    for xml_path in xml_files:
        root = ET.parse(xml_path).getroot()
        if xml_path.parent.name == "values":
            for child in root:
                name = child.attrib.get("name", "")
                if not name:
                    continue
                if child.tag == "color":
                    defined_colors.add(name)
                elif child.tag == "string":
                    defined_strings.add(name)
                elif child.tag == "style":
                    defined_styles.add(name)

    # 2. 扫描全部 XML 与 Kotlin 中的资源引用，确保无悬空引用
    ref_pattern = re.compile(r"@(color|string|style|drawable|mipmap|xml)/([A-Za-z0-9_.]+)")
    for xml_path in xml_files:
        text = xml_path.read_text(encoding="utf-8")
        for kind, target in ref_pattern.findall(text):
            if kind == "color":
                assert target in defined_colors, f"{xml_path.name} 引用了未定义的 color: {target}"
            elif kind == "string":
                assert target in defined_strings, f"{xml_path.name} 引用了未定义的 string: {target}"
            elif kind == "style":
                if target.startswith(("Widget.Material3.", "Widget.AppCompat.")):
                    continue
                assert target in defined_styles, f"{xml_path.name} 引用了未定义的 style: {target}"
            elif kind == "drawable":
                assert target in defined_drawables, f"{xml_path.name} 引用了未定义的 drawable: {target}"
            elif kind == "mipmap":
                assert target in defined_mipmaps, f"{xml_path.name} 引用了未定义的 mipmap: {target}"
            elif kind == "xml":
                assert target in defined_xmls, f"{xml_path.name} 引用了未定义的 xml: {target}"

    # 3. 扫描 Kotlin 源码中的 R.color.* / R.string.* / R.drawable.* 引用
    kt_ref_pattern = re.compile(r"\bR\.(color|string|drawable)\.([A-Za-z0-9_]+)")
    for kt_path in KOTLIN_SRC_DIR.glob("*.kt"):
        kt_text = kt_path.read_text(encoding="utf-8")
        for kind, target in kt_ref_pattern.findall(kt_text):
            if kind == "color":
                assert target in defined_colors, f"{kt_path.name} 引用了未定义的 R.color.{target}"
            elif kind == "string":
                assert target in defined_strings, f"{kt_path.name} 引用了未定义的 R.string.{target}"
            elif kind == "drawable":
                assert target in defined_drawables, f"{kt_path.name} 引用了未定义的 R.drawable.{target}"


def test_main_activity_view_binding_ids_exist_in_layout() -> None:
    """校验 MainActivity.kt 通过 binding.* 访问的控件 ID 均存在于 activity_main.xml。"""
    layout_text = (RES_DIR / "layout" / "activity_main.xml").read_text(encoding="utf-8")
    raw_ids = set(re.findall(r'android:id="@\+id/([A-Za-z0-9_]+)"', layout_text))
    camel_ids = {_snake_to_camel(i) for i in raw_ids}

    main_kt = (KOTLIN_SRC_DIR / "MainActivity.kt").read_text(encoding="utf-8")
    used_bindings = set(re.findall(r"\bbinding\.([A-Za-z0-9_]+)", main_kt)) - {"root"}
    missing = used_bindings - camel_ids
    assert not missing, f"MainActivity 引用了布局中不存在的 binding ID: {missing}"


def test_cross_language_imu_protocol_vector_and_constants() -> None:
    """校验 Python 与 Kotlin ImuPacketCodec 的常量、帧长与参考测试向量完全一致。"""
    codec_kt = (KOTLIN_SRC_DIR / "ImuPacketCodec.kt").read_text(encoding="utf-8")
    test_kt = (KOTLIN_TEST_DIR / "ImuPacketCodecTest.kt").read_text(encoding="utf-8")

    assert "const val PACKET_SIZE = 39" in codec_kt
    assert "const val BODY_SIZE = 31" in codec_kt
    assert f"PACKET_SIZE = {air_mouse_engine.IMU_PACKET_STRUCT.size}" in codec_kt
    assert f"BODY_SIZE = {air_mouse_engine.IMU_BODY_STRUCT.size}" in codec_kt

    key = hashlib.sha256(b"demo-token-2026").digest()
    ref_pkt = air_mouse_engine.pack_imu_packet(
        7,
        air_mouse_engine.FLAG_CLUTCH_ACTIVE,
        0.25,
        -0.5,
        1.25,
        0.0,
        9.8,
        0.0,
        0.0083,
        key,
    )
    assert len(ref_pkt) == 39
    assert ref_pkt.hex() in test_kt


def test_server_udp_free_mode_bidirectional_and_pair_url_ports(tmp_path: Path) -> None:
    """校验服务端 UDP FLAG_FREE_MODE 双向切换及 pair_url 携带原生端所需端口参数。"""

    class _NoopInjector(win_input.WinInputInjector):
        def __init__(self) -> None:
            super().__init__(send_fn=lambda items: len(items))

        def move_relative(self, dx: int, dy: int) -> None:
            pass

    async def _run() -> None:
        srv = air_mouse_server.AirMouseService(
            host="127.0.0.1",
            http_port=0,
            https_port=0,
            udp_port=0,
            enable_tls=False,
            cert_dir=tmp_path / "certs",
            runtime_file=tmp_path / "runtime.json",
            pid_file=tmp_path / "watcher.json",
            token="android-pair-token",
            injector=_NoopInjector(),
            lan_ips=("127.0.0.1", ["127.0.0.1"]),
        )
        meta = await srv.start()
        try:
            parsed = urlparse(meta["pair_url"])
            qs = parse_qs(parsed.query)
            assert qs["token"] == ["android-pair-token"]
            assert qs["hp"] == [str(meta["http_port"])]
            assert qs["up"] == [str(meta["udp_port"])]

            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                # 1. 发送带 FLAG_FREE_MODE 开启包
                pkt_on = air_mouse_engine.pack_imu_packet(
                    1,
                    air_mouse_engine.FLAG_FREE_MODE,
                    0.0,
                    0.0,
                    -0.4,
                    0.0,
                    0.0,
                    9.8,
                    0.01,
                    srv.session_key,
                )
                sock.sendto(pkt_on, ("127.0.0.1", meta["udp_port"]))
                await asyncio.sleep(0.03)
                assert srv.processor.config.free_mode is True

                # 2. 发送不带 FLAG_FREE_MODE 的包应同步关闭 free_mode
                pkt_off = air_mouse_engine.pack_imu_packet(
                    2,
                    0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    9.8,
                    0.01,
                    srv.session_key,
                )
                sock.sendto(pkt_off, ("127.0.0.1", meta["udp_port"]))
                await asyncio.sleep(0.03)
                assert srv.processor.config.free_mode is False
            finally:
                sock.close()
        finally:
            await srv.stop()

    asyncio.run(_run())


def test_github_workflow_and_build_script_exist() -> None:
    """校验云端 APK 自动编译工作流与本地构建脚本就绪。"""
    wf = ROOT_DIR / ".github" / "workflows" / "build-android-apk.yml"
    ps1 = ANDROID_DIR / "build_apk.ps1"
    readme = ANDROID_DIR / "README.md"
    assert wf.is_file()
    assert ps1.is_file()
    assert readme.is_file()
    wf_text = wf.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in wf_text
    assert "\n  push:" not in wf_text
    assert "working-directory: android_client" in wf_text
    assert "assembleDebug" in wf_text
    assert "ConvenientBox-AirMouse-debug.apk" in wf_text

    manifest_text = (ANDROID_DIR / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "android.permission.HIGH_SAMPLING_RATE_SENSORS" in manifest_text

    layout_text = (RES_DIR / "layout" / "activity_main.xml").read_text(encoding="utf-8")
    assert "textMultiLine" not in layout_text
