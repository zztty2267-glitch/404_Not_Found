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

AIR_MOUSE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = AIR_MOUSE_ROOT.parent
ANDROID_DIR = AIR_MOUSE_ROOT / "android_client"
RES_DIR = ANDROID_DIR / "app" / "src" / "main" / "res"
KOTLIN_SRC_DIR = ANDROID_DIR / "app" / "src" / "main" / "java" / "com" / "convenientbox" / "airmouse"
KOTLIN_TEST_DIR = ANDROID_DIR / "app" / "src" / "test" / "java" / "com" / "convenientbox" / "airmouse"
SERVER_DIR = AIR_MOUSE_ROOT / "server"

if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import air_mouse_bt  # noqa: E402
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

    # 3. 扫描 Kotlin 源码中的 R.color.* / R.string.* / R.drawable.* / R.style.* 引用
    kt_ref_pattern = re.compile(r"\bR\.(color|string|drawable|style)\.([A-Za-z0-9_]+)")
    defined_styles_underscore = {s.replace(".", "_") for s in defined_styles}
    for kt_path in KOTLIN_SRC_DIR.glob("*.kt"):
        kt_text = kt_path.read_text(encoding="utf-8")
        for kind, target in kt_ref_pattern.findall(kt_text):
            if kind == "color":
                assert target in defined_colors, f"{kt_path.name} 引用了未定义的 R.color.{target}"
            elif kind == "string":
                assert target in defined_strings, f"{kt_path.name} 引用了未定义的 R.string.{target}"
            elif kind == "drawable":
                assert target in defined_drawables, f"{kt_path.name} 引用了未定义的 R.drawable.{target}"
            elif kind == "style":
                assert target in defined_styles_underscore, f"{kt_path.name} 引用了未定义的 R.style.{target}"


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
    """校验云端 APK 自动编译工作流、本地构建脚本及独立启动器就绪。"""
    wf = REPO_ROOT / ".github" / "workflows" / "build-android-apk.yml"
    ps1 = ANDROID_DIR / "build_apk.ps1"
    readme = ANDROID_DIR / "README.md"
    am_ps1 = AIR_MOUSE_ROOT / "airmouse.ps1"
    am_vbs = AIR_MOUSE_ROOT / "AirMouse.vbs"
    assert wf.is_file()
    assert ps1.is_file()
    assert readme.is_file()
    assert am_ps1.is_file()
    assert am_vbs.is_file()
    assert am_ps1.read_bytes().startswith(b"\xef\xbb\xbf"), "airmouse.ps1 必须使用 UTF-8 BOM"
    assert "toolbox" not in am_ps1.read_text(encoding="utf-8-sig").lower()
    wf_text = wf.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in wf_text
    assert "\n  push:" not in wf_text
    assert "working-directory: air_mouse/android_client" in wf_text
    assert "assembleDebug" in wf_text
    assert "air_mouse/android_client/ConvenientBox-AirMouse-debug.apk" in wf_text

    manifest_text = (ANDROID_DIR / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "android.permission.HIGH_SAMPLING_RATE_SENSORS" in manifest_text

    layout_text = (RES_DIR / "layout" / "activity_main.xml").read_text(encoding="utf-8")
    assert "textMultiLine" not in layout_text

    client_kt = (KOTLIN_SRC_DIR / "AirMouseClient.kt").read_text(encoding="utf-8")
    assert "recreateUdpSocket" in client_kt
    assert "connectionEpoch" in client_kt
    assert "reconnectIfNeeded" in client_kt

    sensor_kt = (KOTLIN_SRC_DIR / "ImuSensorController.kt").read_text(encoding="utf-8")
    assert "hasGravitySample" in sensor_kt

    main_kt = (KOTLIN_SRC_DIR / "MainActivity.kt").read_text(encoding="utf-8")
    assert "onWindowFocusChanged" in main_kt
    assert "syncClutchToSensor" in main_kt
    assert "hideSoftInputFromWindow" in main_kt


def test_android_aurora_and_tactile_ui_modules() -> None:
    """校验重构后的曜石流光背景、光学触控舞台、棘轮滚轮与物理触觉模块完整且符合 AGSL 约束。"""
    expected_modules = [
        "AuroraSilkView.kt",
        "TactileTrackpadView.kt",
        "TactileWheelStripView.kt",
        "TactileFeedbackHelper.kt",
    ]
    for mod in expected_modules:
        assert (KOTLIN_SRC_DIR / mod).is_file(), f"缺少重构后的底层 UI 模块: {mod}"

    aurora_kt = (KOTLIN_SRC_DIR / "AuroraSilkView.kt").read_text(encoding="utf-8")
    assert "RuntimeShader" in aurora_kt
    assert "Build.VERSION_CODES.TIRAMISU" in aurora_kt
    assert "CanvasSilkRenderer" in aurora_kt
    assert "half4 main(float2 fragCoord)" in aurora_kt
    assert "float2x2" in aurora_kt
    assert "mat2(" not in aurora_kt, "AGSL 禁用 mat2，必须使用 float2x2"

    layout_text = (RES_DIR / "layout" / "activity_main.xml").read_text(encoding="utf-8")
    custom_views = set(re.findall(r"com\.convenientbox\.airmouse\.([A-Za-z0-9_]+)", layout_text))
    assert {"AuroraSilkView", "PcInputEditText", "TactileTrackpadView", "TactileWheelStripView"} <= custom_views
    for cls_name in custom_views:
        assert (KOTLIN_SRC_DIR / f"{cls_name}.kt").is_file(), f"布局引用了不存在的自定义 View: {cls_name}"

    # Impeccable Critique 审查整改约束：无 Eyebrow Kicker、矢量图标替代 Unicode、无障碍描述齐全
    assert "tv_pad_badge" not in layout_text, "不允许保留 Eyebrow Kicker 标签 tv_pad_badge"
    assert "android:contentDescription=" in layout_text
    assert "@drawable/ic_key_backspace" in layout_text
    assert "@drawable/ic_key_enter" in layout_text

    main_kt = (KOTLIN_SRC_DIR / "MainActivity.kt").read_text(encoding="utf-8")
    assert "onBackPressedDispatcher" in main_kt
    assert "Snackbar" in main_kt
    assert "setOnShowListener" in main_kt

    trackpad_kt = (KOTLIN_SRC_DIR / "TactileTrackpadView.kt").read_text(encoding="utf-8")
    assert "LAYER_TYPE_HARDWARE" not in trackpad_kt, "禁止为透明大舞台分配额外离屏硬件纹理"

    # Unslop 全局排版与精密动效约束：去 700 粗体、去半像素碎片字号、去轻浮过冲动画、去 Web 端 Unicode 假图标
    assert 'android:textStyle="bold"' not in layout_text
    for bad_sp in ("11.5sp", "12.5sp", "13.5sp", "14.5sp", "15.5sp"):
        assert bad_sp not in layout_text, f"不允许使用碎片半像素字号: {bad_sp}"

    tactile_kt = (KOTLIN_SRC_DIR / "TactileFeedbackHelper.kt").read_text(encoding="utf-8")
    assert "OvershootInterpolator" not in tactile_kt

    web_html = (SERVER_DIR / "air_mouse_web" / "index.html").read_text(encoding="utf-8")
    assert "⌫" not in web_html and "↵" not in web_html

    # Polish 控件微交互质感断言：越界取消、长按连发、右键区分触感、飞轮余韵、状态胶囊与草稿联动
    assert "scaledTouchSlop" in tactile_kt
    assert "attachRepeatableKeyPhysics" in tactile_kt
    assert "rightClickCrisp" in tactile_kt

    wheel_kt = (KOTLIN_SRC_DIR / "TactileWheelStripView.kt").read_text(encoding="utf-8")
    assert "coastVelocityPx" in wheel_kt
    assert "pauseVisuals" in wheel_kt

    assert "bg_glass_pill_connected" in main_kt
    assert "doAfterTextChanged" in main_kt
    assert "attachRepeatableKeyPhysics" in main_kt

    web_js = (SERVER_DIR / "air_mouse_web" / "app.js").read_text(encoding="utf-8")
    assert "has-draft" in web_js
    assert "--wheel-shift" in web_js

    # 逻辑纠错、去冗余与防御性回归断言
    aurora_kt = (KOTLIN_SRC_DIR / "AuroraSilkView.kt").read_text(encoding="utf-8")
    assert "choreographerPosted" in aurora_kt
    assert "fun isSystemAnimatorEnabled(" not in aurora_kt

    assert "fun applyAlpha(" not in trackpad_kt
    assert "fun lerpColor(" not in trackpad_kt
    assert "fun lerpColor(" not in wheel_kt

    sensor_kt = (KOTLIN_SRC_DIR / "ImuSensorController.kt").read_text(encoding="utf-8")
    assert "as? SensorManager" in sensor_kt

    assert "activeRepeatCancels" in main_kt
    assert "repeatCancelFns" in web_js

    # 单手空中飞鼠交互重构、滚轮动态棘轮与顶栏安全区双重避让回归断言
    assert "freezeForClick" in sensor_kt
    assert "isAutoRestFrozen" in sensor_kt
    assert "setManualPaused" in sensor_kt
    assert "wheelDetent" in tactile_kt
    assert "pauseClutchTap" in tactile_kt
    assert "setSystemGestureExclusionRects" in wheel_kt
    assert "resolveStatusBarFallbackPx" in main_kt
    assert "padDragHeld" in main_kt
    assert "pauseResetHeld" in main_kt
    assert "onAutoRestStateChanged" in main_kt

    prefs_kt = (KOTLIN_SRC_DIR / "PairingConfig.kt").read_text(encoding="utf-8")
    assert '"one_hand_free_mode", true' in prefs_kt

    gradle_kts = (ANDROID_DIR / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    assert "versionCode = 2" in gradle_kts
    assert 'versionName = "2.0.0"' in gradle_kts

    # 方案 D 双模加密（蓝牙 RFCOMM + WSS 证书钉扎）安全契约回归断言
    manifest_text = (ANDROID_DIR / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert 'android:usesCleartextTraffic="false"' in manifest_text
    assert "android.permission.BLUETOOTH_CONNECT" in manifest_text
    assert "ACCESS_FINE_LOCATION" not in manifest_text
    assert "BLUETOOTH_SCAN" not in manifest_text

    net_sec_xml = (RES_DIR / "xml" / "network_security_config.xml").read_text(encoding="utf-8")
    assert 'cleartextTrafficPermitted="false"' in net_sec_xml

    client_kt = (KOTLIN_SRC_DIR / "AirMouseClient.kt").read_text(encoding="utf-8")
    assert "ws://" not in client_kt, "禁止保留明文 ws:// 控制通道"
    assert "wss://" in client_kt
    assert "Authorization" in client_kt
    assert "MessageDigest.isEqual" in client_kt
    assert "X509TrustManager" in client_kt
    assert "BluetoothAirMouseTransport" in client_kt

    bt_codec_kt = (KOTLIN_SRC_DIR / "BtFrameCodec.kt").read_text(encoding="utf-8")
    bt_transport_kt = (KOTLIN_SRC_DIR / "BluetoothAirMouseTransport.kt").read_text(encoding="utf-8")
    assert air_mouse_bt.AIR_MOUSE_BT_UUID in bt_codec_kt
    assert "createRfcommSocketToServiceRecord" in bt_transport_kt

    # 跨语言蓝牙 IMU 帧参考字节向量对齐（3 字节头 + 31 字节主体 = 34 字节）
    test_kt = (KOTLIN_TEST_DIR / "ImuPacketCodecTest.kt").read_text(encoding="utf-8")
    py_bt_body = air_mouse_engine.IMU_BODY_STRUCT.pack(
        7, air_mouse_engine.FLAG_CLUTCH_ACTIVE, 0.25, -0.5, 1.25, 0.0, 9.8, 0.0, 83
    )
    py_bt_frame = air_mouse_bt.encode_bt_frame(air_mouse_bt.FRAME_IMU, py_bt_body)
    assert len(py_bt_frame) == 34
    assert py_bt_frame.hex() in test_kt

    manual_dlg_xml = (RES_DIR / "layout" / "dialog_manual_connect.xml").read_text(encoding="utf-8")
    assert "et_cert_pin" in manual_dlg_xml
    assert "TRANSPORT_BLUETOOTH" in prefs_kt
    assert "normalizedCertPin" in prefs_kt

    # 触控板/滚轮条/设置抽屉交互防漂移回归断言
    assert "padInteractionPaused" in main_kt
    assert "wheelStripPaused" in main_kt
    assert "settingsDrawerOpen" in main_kt
    pad_scroll_match = re.search(
        r"if\s*\(padScrolling\)\s*\{(?P<body>.*?)\n\s*\}\s*\n\s*\}\s*else if",
        main_kt,
        re.DOTALL,
    )
    assert pad_scroll_match is not None, "MainActivity.kt 缺少 padScrolling 分支"
    assert "clearClickFreeze" not in pad_scroll_match.group("body"), "常开主区滚轮分支禁止调用 clearClickFreeze()"
    wheel_listener_match = re.search(
        r"binding\.wheelStrip\.setOnTouchListener\s*\{(?P<body>.*?)\n\s*\}\s*\n\s*\}\s*\n\s*private fun triggerRecenterFeedback",
        main_kt,
        re.DOTALL,
    )
    assert wheel_listener_match is not None, "MainActivity.kt 缺少 wheelStrip.setOnTouchListener"
    wheel_body = wheel_listener_match.group("body")
    assert "wheelStripPaused = true" in wheel_body
    assert "wheelStripPaused = false" in wheel_body

    # Android 安全加固与离合防误触回归断言
    assert (RES_DIR / "xml" / "data_extraction_rules.xml").is_file()
    assert 'android:dataExtractionRules="@xml/data_extraction_rules"' in manifest_text
    assert 'android:exported="false"' in manifest_text
    assert "ACCESS_NETWORK_STATE" not in manifest_text
    assert "BLUETOOTH_ADMIN" not in manifest_text
    assert "isValidHost" in prefs_kt
    assert "isValidToken" in prefs_kt
    assert "OkHostnameVerifier" in client_kt
    assert "followRedirects(false)" in client_kt
    assert "BOND_BONDED" in bt_transport_kt
    assert "tapPointerAllowed" in main_kt
    assert "wasImeVisible" in main_kt
    assert main_kt.count("override fun onResume(") == 1
    assert "OkHostnameVerifier.INSTANCE" not in client_kt
    assert "rawUserInfo" in prefs_kt

    # 防呆：禁止在 Kotlin 代码中写未带 .toInt() 或 L 的 >= 0x80000000 颜色十六进制字面量（Kotlin 会推断为 Long）
    unsigned_hex_pattern = re.compile(r"0x[89a-fA-F][0-9a-fA-F]{7}(?!\.toInt\(\)|L)")
    for kt_path in KOTLIN_SRC_DIR.glob("*.kt"):
        kt_text = kt_path.read_text(encoding="utf-8")
        bad_matches = unsigned_hex_pattern.findall(kt_text)
        assert not bad_matches, f"{kt_path.name} 包含未加 .toInt() 的高位十六进制字面量: {bad_matches}"
