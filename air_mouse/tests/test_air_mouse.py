"""ConvenientBox 手机空中飞鼠服务端、算法、TLS 证书与 Windows 注入对抗性测试。"""

from __future__ import annotations

import asyncio
import ctypes
import json
import math
from pathlib import Path
import socket
import ssl
import sys
from typing import Any

import aiohttp
from cryptography import x509
import pytest

AIR_MOUSE_ROOT = Path(__file__).resolve().parent.parent
SERVER_DIR = AIR_MOUSE_ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import air_mouse_bt  # noqa: E402
import air_mouse_config  # noqa: E402
import air_mouse_engine  # noqa: E402
import air_mouse_server  # noqa: E402
import air_mouse_tls  # noqa: E402
import win_input  # noqa: E402


# ---------------------------------------------------------------------------
# 1. 核心算法与 UDP 协议测试
# ---------------------------------------------------------------------------


def test_one_euro_filter_smooths_jitter_and_tracks_fast_motion() -> None:
    flt = air_mouse_engine.OneEuroFilter(min_cutoff=0.6, beta=0.03, d_cutoff=1.0)
    # 模拟 100Hz 下 10Hz 生理微颤（正弦抖动，幅值 0.05 rad/s）
    noisy = [0.05 * math.sin(2.0 * math.pi * 10.0 * (i * 0.01)) for i in range(80)]
    smoothed = [flt.filter(v, 0.01) for v in noisy]
    # 稳定后低速抖动幅度应大幅衰减
    assert max(abs(x) for x in smoothed[30:]) < 0.015

    # 高速阶跃输入应快速逼近目标值
    for _ in range(15):
        out = flt.filter(3.0, 0.01)
    assert out > 2.5


def test_roll_compensation_and_ios_gravity_alignment() -> None:
    cfg = air_mouse_engine.AirMouseConfig(deadzone_rad=0.0, sensitivity=1000.0)
    proc = air_mouse_engine.AirMouseProcessor(cfg)

    # 模拟手机侧歪 45 度握持（重力矢量指向右上 45°），手腕严格绕真实重力轴水平向右旋转
    angle = math.pi / 4.0
    gx_u, gy_u, gz_u = math.sin(angle), math.cos(angle), 0.0
    omega_yaw = -0.8  # 绕世界正上轴顺时针转动 -> 指针应严格向右 (dx > 0, dy == 0)
    wx, wy, wz = omega_yaw * gx_u, omega_yaw * gy_u, omega_yaw * gz_u

    total_dx, total_dy = 0, 0
    t = 10.0
    for _ in range(8):
        dx, dy = proc.process_imu(wx, wy, wz, gx_u * 9.8, gy_u * 9.8, 0.0, 0.01, now=t)
        total_dx += dx
        total_dy += dy
        t += 0.01

    assert total_dx > 30
    assert total_dy == 0

    # iOS 重力矢量与 Android 相反，开启 is_ios_coord=True 传入取反重力应产出完全一致方向
    proc_ios = air_mouse_engine.AirMouseProcessor(cfg)
    ios_dx, ios_dy = 0, 0
    t = 10.0
    for _ in range(8):
        dx, dy = proc_ios.process_imu(
            wx, wy, wz, -gx_u * 9.8, -gy_u * 9.8, 0.0, 0.01, is_ios_coord=True, now=t
        )
        ios_dx += dx
        ios_dy += dy
        t += 0.01
    assert ios_dx == total_dx
    assert ios_dy == 0


def test_vertical_pitch_continuity_across_90_deg() -> None:
    """躺姿胸前握持接近竖直平面并微幅跨越 90 度时，上下俯仰方向不得突跳反转。"""
    cfg = air_mouse_engine.AirMouseConfig(deadzone_rad=0.0, sensitivity=1000.0)
    proc = air_mouse_engine.AirMouseProcessor(cfg)

    t = 1.0
    # 手机略向后仰 (gz > 0)，然后微幅越过竖直 (gz < 0)，保持绕 +X 抬腕角速度
    steps = [
        (0.6, 0.0, 9.75, 0.25),
        (0.6, 0.0, 9.78, 0.08),
        (0.6, 0.0, 9.78, -0.08),
    ]
    dys: list[int] = []
    for wx, gx, gy, gz in steps:
        _, dy = proc.process_imu(wx, 0.0, 0.0, gx, gy, gz, 0.02, now=t)
        dys.append(dy)
        t += 0.02
    assert all(dy <= 0 for dy in dys)
    assert dys[-1] < 0


def test_bias_calibration_and_heisenberg_click_stabilization() -> None:
    cfg = air_mouse_engine.AirMouseConfig(
        deadzone_rad=0.01,
        bias_still_rad=0.05,
        bias_still_ms=100.0,
        bias_ema_alpha=0.2,
        click_freeze_ms=120.0,
        rollback_window_ms=60.0,
        drag_unlock_deg=2.5,
    )
    proc = air_mouse_engine.AirMouseProcessor(cfg)

    # 1. 静止温漂收敛（存在 0.025 rad/s 零偏）
    t = 1.0
    for _ in range(30):
        dx, dy = proc.process_imu(0.0, 0.0, 0.025, 0.0, 0.0, 9.8, 0.01, now=t)
        t += 0.01
    assert proc._bias[2] > 0.015

    # 2. 按下音量键前 30ms 产生按压侧倾尖峰，触发预按压回溯 + 120ms 冻结
    proc.reset_motion_state()
    moved_x = 0
    for _ in range(3):
        dx, _ = proc.process_imu(0.0, 0.0, -0.5, 0.0, 0.0, 9.8, 0.01, now=t)
        moved_x += dx
        t += 0.01
    assert moved_x > 0

    back_dx, back_dy = proc.on_button_down("left", now=t)
    assert back_dx < 0  # 回退按压发力带来的微偏移
    assert back_dy == 0

    # 冻结期间微小手抖应被抑制为 0
    t += 0.02
    f_dx, f_dy = proc.process_imu(0.0, 0.0, -0.1, 0.0, 0.0, 9.8, 0.02, now=t)
    assert (f_dx, f_dy) == (0, 0)

    # 按住左键持续大幅移动超过 drag_unlock_deg (2.5°) 后，自动解锁进入拖拽
    drag_dx = 0
    for _ in range(5):
        t += 0.02
        dx, _ = proc.process_imu(0.0, 0.0, -1.2, 0.0, 0.0, 9.8, 0.02, now=t)
        drag_dx += dx
    assert drag_dx > 10


def test_udp_packet_pack_verify_and_anti_replay() -> None:
    key = b"test-session-secret-key-32-bytes"
    pkt = air_mouse_engine.pack_imu_packet(
        42,
        air_mouse_engine.FLAG_CLUTCH_ACTIVE | air_mouse_engine.FLAG_IOS_COORD,
        0.1,
        -0.2,
        0.3,
        0.0,
        0.0,
        -9.8,
        0.0083,
        key,
    )
    assert len(pkt) == 39

    parsed = air_mouse_engine.unpack_and_verify_imu_packet(pkt, key, last_seq=41)
    assert parsed is not None
    seq, flags, gx, gy, gz, *_ = parsed
    assert seq == 42
    assert flags == (air_mouse_engine.FLAG_CLUTCH_ACTIVE | air_mouse_engine.FLAG_IOS_COORD)
    assert math.isclose(gx, 0.1, abs_tol=1e-5)

    # 重放同 seq 必须拒绝
    assert air_mouse_engine.unpack_and_verify_imu_packet(pkt, key, last_seq=42) is None

    # 篡改载荷 1 字节必须拒绝
    tampered = bytearray(pkt)
    tampered[6] ^= 0xFF
    assert air_mouse_engine.unpack_and_verify_imu_packet(bytes(tampered), key, last_seq=1) is None


# ---------------------------------------------------------------------------
# 2. 本地 Root CA 与动态 SAN 证书签发测试
# ---------------------------------------------------------------------------


def test_local_ca_and_dynamic_san_resign(tmp_path: Path) -> None:
    cert_dir = tmp_path / "certs"
    bundle1 = air_mouse_tls.ensure_local_certs(cert_dir, ["192.168.10.20"])
    assert bundle1 is not None
    assert bundle1.ca_cert_der.is_file()
    ctx = bundle1.build_ssl_context()
    assert isinstance(ctx, ssl.SSLContext)

    ca1 = x509.load_pem_x509_certificate(bundle1.ca_cert_pem.read_bytes())
    srv1 = x509.load_pem_x509_certificate(bundle1.server_cert_pem.read_bytes())
    san1 = srv1.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    ip_strs_1 = {str(ip) for ip in san1.get_values_for_type(x509.IPAddress)}
    assert {"192.168.10.20", "127.0.0.1"}.issubset(ip_strs_1)

    # IP 变化时自动重签叶证书，但必须复用同一张 Root CA（用户无需在 iPhone 重装描述文件）
    bundle2 = air_mouse_tls.ensure_local_certs(cert_dir, ["192.168.10.20", "10.0.0.55"])
    assert bundle2 is not None
    ca2 = x509.load_pem_x509_certificate(bundle2.ca_cert_pem.read_bytes())
    srv2 = x509.load_pem_x509_certificate(bundle2.server_cert_pem.read_bytes())
    assert ca1.serial_number == ca2.serial_number
    assert srv1.serial_number != srv2.serial_number
    san2 = srv2.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    ip_strs_2 = {str(ip) for ip in san2.get_values_for_type(x509.IPAddress)}
    assert "10.0.0.55" in ip_strs_2


def test_rank_windows_ipconfig_prefers_physical_gateway_adapter() -> None:
    sample = """
Unknown adapter Meta:

   IPv4 Address. . . . . . . . . . . : 198.18.0.1
   Default Gateway . . . . . . . . . : 198.18.0.2

Ethernet adapter VMware Network Adapter VMnet8:

   IPv4 Address. . . . . . . . . . . : 192.168.180.1
   Default Gateway . . . . . . . . . :

Ethernet adapter vEthernet (Default Switch):

   IPv4 Address. . . . . . . . . . . : 172.21.112.1
   Default Gateway . . . . . . . . . :

Ethernet adapter 以太网:

   IPv4 Address. . . . . . . . . . . : 172.30.80.141
   Default Gateway . . . . . . . . . : 172.30.255.254
"""
    ranked = air_mouse_tls.rank_windows_ipconfig_ips(sample)
    assert ranked[0] == "172.30.80.141"
    assert "198.18.0.1" not in ranked


# ---------------------------------------------------------------------------
# 3. Windows 输入注入编码与虚拟桌面坐标映射测试
# ---------------------------------------------------------------------------


def test_win_input_unicode_surrogate_and_virtual_desktop_mapping() -> None:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(win_input.INPUT) == 40

    # 中文 2 字 (4 INPUT) + 非 BMP Emoji '😀' 代理对 (4 INPUT) = 8 INPUT 原子提交
    items = win_input.encode_unicode_inputs("你好😀")
    assert len(items) == 8
    assert items[4].ki.wScan == 0xD83D
    assert items[6].ki.wScan == 0xDE00
    assert items[4].ki.dwFlags == win_input.KEYEVENTF_UNICODE
    assert items[5].ki.dwFlags == (win_input.KEYEVENTF_UNICODE | win_input.KEYEVENTF_KEYUP)

    # 异构双屏（副屏在左侧负坐标 vx=-1920, vw=3840）映射测试
    nx_min, ny_min, cx, cy = win_input.compute_virtual_desktop_abs(-2500, -10, -1920, 0, 3840, 1080)
    assert (nx_min, ny_min, cx, cy) == (0, 0, -1920, 0)

    nx_max, ny_max, cx2, cy2 = win_input.compute_virtual_desktop_abs(5000, 3000, -1920, 0, 3840, 1080)
    assert (nx_max, ny_max, cx2, cy2) == (65535, 65535, 1919, 1079)


def test_win_input_injector_releases_stuck_buttons() -> None:
    recorded: list[list[win_input.INPUT]] = []

    def _fake_send(items: list[win_input.INPUT]) -> int:
        recorded.append(items)
        return len(items)

    injector = win_input.WinInputInjector(
        send_fn=_fake_send,
        cursor_pos_fn=lambda: (500, 500),
        virtual_bounds_fn=lambda: (0, 0, 1920, 1080),
        primary_size_fn=lambda: (1920, 1080),
    )
    injector.mouse_button("left", "down")
    assert "left" in injector._pressed_buttons
    injector.release_all_buttons()
    assert injector._pressed_buttons == set()
    assert recorded[-1][0].mi.dwFlags == win_input.MOUSEEVENTF_LEFTUP

    if win_input.os.name == "nt":
        k32, u32 = win_input.WinInputInjector._configure_clipboard_apis()
        assert k32.GlobalAlloc.restype is ctypes.c_void_p
        assert k32.GlobalLock.restype is ctypes.c_void_p
        assert u32.GetClipboardData.restype is ctypes.c_void_p
        assert u32.SetClipboardData.restype is ctypes.c_void_p


# ---------------------------------------------------------------------------
# 4. 服务端端到端异步集成测试 (HTTP/HTTPS/WSS/UDP/QR)
# ---------------------------------------------------------------------------


def test_air_mouse_server_end_to_end(tmp_path: Path) -> None:
    events: list[tuple[str, Any]] = []

    class _FakeInjector(win_input.WinInputInjector):
        def __init__(self) -> None:
            super().__init__(send_fn=lambda items: len(items))

        def move_relative(self, dx: int, dy: int) -> None:
            events.append(("move", (dx, dy)))

        def move_center(self) -> None:
            events.append(("center", None))

        def mouse_button(self, button: str, action: str) -> None:
            if action == "down":
                self._pressed_buttons.add(button)
            elif action == "up":
                self._pressed_buttons.discard(button)
            events.append(("button", (button, action)))

        def release_all_buttons(self) -> None:
            if self._pressed_buttons:
                events.append(("release_all", tuple(sorted(self._pressed_buttons))))
                self._pressed_buttons.clear()

        def mouse_wheel(self, delta_y: int, delta_x: int = 0) -> None:
            events.append(("wheel", (delta_y, delta_x)))

        def send_text(self, text: str) -> None:
            events.append(("text", text))

        def send_key_combo(self, combo_name: str) -> None:
            events.append(("combo", combo_name))

    async def _scenario() -> None:
        fake_inj = _FakeInjector()
        srv = air_mouse_server.AirMouseService(
            host="127.0.0.1",
            http_port=0,
            https_port=0,
            udp_port=0,
            enable_tls=True,
            cert_dir=tmp_path / "certs",
            runtime_file=tmp_path / "runtime.json",
            pid_file=tmp_path / "watcher.json",
            token="test-secret-token-xyz",
            injector=fake_inj,
            lan_ips=("127.0.0.1", ["127.0.0.1"]),
        )
        meta = await srv.start()
        try:
            assert meta["tls_enabled"] is True
            assert (tmp_path / "runtime.json").is_file()
            assert (tmp_path / "watcher.json").is_file()

            # 1. QR Data URI 离线生成校验
            uri = air_mouse_server.build_qr_data_uri(meta["pair_url"])
            assert uri.startswith("data:image/png;base64,")

            # 2. HTTP 引导与证书下载
            async with aiohttp.ClientSession() as session:
                async with session.get(f"http://127.0.0.1:{meta['http_port']}/setup") as resp:
                    assert resp.status == 200
                    assert "ConvenientBox" in await resp.text()
                async with session.get(f"http://127.0.0.1:{meta['http_port']}/ca.crt") as resp:
                    assert resp.status == 200
                    ca_der = await resp.read()
                    assert len(ca_der) > 400
                async with session.get(f"http://127.0.0.1:{meta['http_port']}/health") as resp:
                    health = await resp.json()
                    assert health["ok"] is True
                    assert "token" not in health

                # 3. 使用生成的 Root CA 验证 HTTPS 与 WSS，先测无 Token 拒绝
                client_ssl = ssl.create_default_context(cafile=str(srv.cert_bundle.ca_cert_pem))
                async with session.get(
                    f"https://127.0.0.1:{meta['https_port']}/", ssl=client_ssl
                ) as resp:
                    assert resp.status == 200

                with pytest.raises(aiohttp.WSServerHandshakeError) as exc_info:
                    await session.ws_connect(
                        f"wss://127.0.0.1:{meta['https_port']}/ws?token=wrong",
                        ssl=client_ssl,
                    )
                assert exc_info.value.status == 403

                # 4. 合法 Token 建立 WSS 控制会话
                async with session.ws_connect(
                    f"wss://127.0.0.1:{meta['https_port']}/ws?token=test-secret-token-xyz",
                    ssl=client_ssl,
                ) as ws:
                    cfg_msg = await ws.receive_json()
                    assert cfg_msg["type"] == "config"

                    await ws.send_json({"type": "touch_move", "dx": 10.0, "dy": -5.0})
                    await ws.send_json({"type": "text", "text": "机械臂测试😀"})
                    await ws.send_json({"type": "key_combo", "name": "ctrl+c"})
                    await ws.send_json({"type": "wheel", "dy": 120, "dx": 0})
                    await ws.send_json({"type": "mouse_button", "button": "left", "action": "down"})
                    await ws.send_json({"type": "recenter"})
                    await ws.send_json({"type": "ping"})

                    pong = await ws.receive_json()
                    assert pong["type"] == "pong"

                # WS 断开后必须自动释放未抬起的左键
                assert ("release_all", ("left",)) in events
                assert ("text", "机械臂测试😀") in events
                assert ("combo", "ctrl+c") in events
                assert ("wheel", (120, 0)) in events
                assert ("center", None) in events

            # 5. UDP 高频二进制信道：合法帧驱动移动，篡改帧被拒绝
            events.clear()
            udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                good_pkt = air_mouse_engine.pack_imu_packet(
                    1,
                    air_mouse_engine.FLAG_CLUTCH_ACTIVE,
                    0.0,
                    0.0,
                    -1.2,
                    0.0,
                    0.0,
                    9.8,
                    0.02,
                    srv.session_key,
                )
                bad_pkt = bytearray(good_pkt)
                bad_pkt[-1] ^= 0xFF
                udp_sock.sendto(bytes(bad_pkt), ("127.0.0.1", meta["udp_port"]))
                await asyncio.sleep(0.03)
                assert events == []

                udp_sock.sendto(good_pkt, ("127.0.0.1", meta["udp_port"]))
                await asyncio.sleep(0.04)
                assert any(kind == "move" and val[0] > 0 for kind, val in events)

                # 6. 模拟 App 0.05 秒内迅速重连 WS，旧序号 seq=1 应立即被服务端重新接受
                events.clear()
                async with aiohttp.ClientSession() as session2:
                    async with session2.ws_connect(
                        f"wss://127.0.0.1:{meta['https_port']}/ws?token=test-secret-token-xyz",
                        ssl=client_ssl,
                    ) as ws2:
                        _ = await ws2.receive_json()
                        udp_sock.sendto(good_pkt, ("127.0.0.1", meta["udp_port"]))
                        await asyncio.sleep(0.04)
                        assert any(kind == "move" and val[0] > 0 for kind, val in events)
            finally:
                udp_sock.close()
        finally:
            await srv.stop()
            assert not (tmp_path / "runtime.json").exists()
            assert not (tmp_path / "watcher.json").exists()

    asyncio.run(_scenario())


def test_clipboard_concurrent_paste_generation_and_open_retry() -> None:
    """并发两次剪贴板粘贴时，仅最后一次代次恢复原剪贴板，且 OpenClipboard 撞锁可短重试恢复。"""
    import time

    clipboard_state = {"text": "原始内容"}
    set_history: list[str] = []

    injector = win_input.WinInputInjector(send_fn=lambda items: len(items))
    injector._clipboard_restore_delay = 0.06
    injector._get_clipboard_text = lambda: clipboard_state["text"]  # type: ignore[method-assign]

    def _fake_set(val: str) -> bool:
        clipboard_state["text"] = val
        set_history.append(val)
        return True

    injector._set_clipboard_text = _fake_set  # type: ignore[method-assign]

    # 连续两次长文本粘贴
    injector._paste_via_clipboard("第一条长语音文本内容ABC")
    time.sleep(0.015)
    injector._paste_via_clipboard("第二条长语音文本内容XYZ")
    time.sleep(0.12)

    # 第一条的恢复线程必须被代数保护跳过，最后一次粘贴完成后剪贴板恢复为最初内容或第二条的备份
    assert set_history[0] == "第一条长语音文本内容ABC"
    assert set_history[1] == "第二条长语音文本内容XYZ"
    assert len(set_history) == 3

    # OpenClipboard 撞锁前两次失败、第三次成功应返回 True
    class _FlakyU32:
        def __init__(self) -> None:
            self.calls = 0

        def OpenClipboard(self, _hwnd: Any) -> bool:
            self.calls += 1
            return self.calls >= 3

    u32_stub = _FlakyU32()
    assert win_input.WinInputInjector._open_clipboard_with_retry(u32_stub, retries=5) is True
    assert u32_stub.calls == 3


def test_server_port_conflict_cleans_up_resources(tmp_path: Path) -> None:
    """端口冲突导致启动失败时，必须回滚清理半初始化资源与运行时元数据。"""

    async def _run() -> None:
        occupier = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupier.bind(("127.0.0.1", 0))
        occupier.listen(1)
        busy_port = occupier.getsockname()[1]

        srv = air_mouse_server.AirMouseService(
            host="127.0.0.1",
            http_port=busy_port,
            https_port=0,
            udp_port=0,
            enable_tls=False,
            cert_dir=tmp_path / "certs",
            runtime_file=tmp_path / "runtime.json",
            pid_file=tmp_path / "watcher.json",
            injector=win_input.WinInputInjector(send_fn=lambda items: len(items)),
            lan_ips=("127.0.0.1", ["127.0.0.1"]),
        )
        try:
            with pytest.raises(OSError) as exc_info:
                await srv.start()
            assert "端口绑定失败" in str(exc_info.value)
            assert srv._runner is None
            assert srv._udp_transport is None
            assert not (tmp_path / "runtime.json").exists()
        finally:
            occupier.close()

    asyncio.run(_run())


def test_web_client_hardening_guards() -> None:
    """校验 iOS/Web 客户端包含省电按需推流、切后台释键与 localStorage 持久化。"""
    app_js = (SERVER_DIR / "air_mouse_web" / "app.js").read_text(encoding="utf-8")
    assert "localStorage" in app_js
    assert "visibilitychange" in app_js
    assert "releaseHeldControls" in app_js
    assert "wasEmitting" in app_js
    assert "syncPrefsToServer" in app_js


def test_adversarial_security_and_state_invariants(tmp_path: Path) -> None:
    """红队对抗性审计：验证 NaN/Inf 投毒免疫、非法按钮不锁死状态、跨行网关解析与短句直输。"""
    # 1. NaN/Inf/零重力输入不能毒化滤波器或残差状态
    proc = air_mouse_engine.AirMouseProcessor(
        air_mouse_engine.AirMouseConfig(deadzone_rad=0.0, sensitivity=1000.0)
    )
    assert proc.process_imu(float("nan"), 0.0, 0.0, 0.0, 0.0, 9.8, 0.01, now=1.0) == (0, 0)
    assert proc.process_imu(0.0, float("inf"), 0.0, 0.0, 0.0, 9.8, 0.01, now=1.01) == (0, 0)
    assert proc.process_imu(0.0, 0.0, -0.8, 0.0, 0.0, 0.0, float("-inf"), now=1.02) == (0, 0)
    assert proc.process_touchpad(float("nan"), 10.0, now=1.03) == (0, 0)
    # 投毒后紧接着发送正常运动帧，必须精准响应且无 NaN 残留
    dx, dy = proc.process_imu(0.0, 0.0, -1.0, 0.0, 0.0, 9.8, 0.02, now=1.04)
    assert dx > 0 and dy == 0

    # 2. 非法按钮名不得污染 _pressed_buttons，合法重复 down 幂等保护
    assert proc.on_button_down("hack_btn", now=1.05) == (0, 0)
    assert proc._pressed_buttons == set()
    proc.on_button_down("left", now=1.06)
    assert proc._pressed_buttons == {"left"}
    assert proc.on_button_down("left", now=1.07) == (0, 0)  # 重复按下幂等

    # 3. update_config 钳位越界/NaN 参数
    proc.update_config(sensitivity=1e9, touch_sensitivity=float("nan"))
    assert proc.config.sensitivity == 4000.0
    assert proc.config.touch_sensitivity == 1.4

    # 4. WinInputInjector 重复按下左键幂等 + 50 字语音短句不触发剪贴板粘贴
    sent_batches: list[list[win_input.INPUT]] = []
    inj = win_input.WinInputInjector(send_fn=lambda items: sent_batches.append(items) or len(items))
    inj.mouse_button("left", "down")
    inj.mouse_button("left", "down")
    assert len(sent_batches) == 1
    paste_called = {"flag": False}
    inj._paste_via_clipboard = lambda _t: paste_called.__setitem__("flag", True)  # type: ignore[method-assign]
    inj.send_text("今天下午三点在会议室讨论机械臂手机激光笔方案请准时参加谢谢" * 1)  # 30字 <= 80
    assert paste_called["flag"] is False
    assert len(sent_batches) == 2

    # 5. ipconfig 跨行 IPv6+IPv4 网关与 0.0.0.0 无效占位区分
    ipcfg = """
Ethernet adapter 虚晃一枪:
   IPv4 Address. . . . . . . . . . . : 10.10.10.2
   Default Gateway . . . . . . . . . : 0.0.0.0

Ethernet adapter RealEth:
   IPv4 Address. . . . . . . . . . . : 192.168.50.88
   Default Gateway . . . . . . . . . : fe80::1%12
                                       192.168.50.1
"""
    ranked = air_mouse_tls.rank_windows_ipconfig_ips(ipcfg)
    assert ranked[0] == "192.168.50.88"

    # 6. WS 端到端对抗：发非法按钮、超大滚轮与超长文本不得崩溃或锁死离合
    recorded: list[tuple[str, Any]] = []

    class _SpyInj(win_input.WinInputInjector):
        def __init__(self) -> None:
            super().__init__(send_fn=lambda items: len(items))

        def mouse_wheel(self, delta_y: int, delta_x: int = 0) -> None:
            recorded.append(("wheel", delta_y))

        def send_text(self, text: str) -> None:
            recorded.append(("text_len", len(text)))

    async def _ws_adversarial() -> None:
        srv = air_mouse_server.AirMouseService(
            host="127.0.0.1",
            http_port=0,
            https_port=0,
            udp_port=0,
            enable_tls=False,
            cert_dir=tmp_path / "certs",
            runtime_file=tmp_path / "rt.json",
            pid_file=tmp_path / "pid.json",
            token="adv-tok",
            injector=_SpyInj(),
            lan_ips=("127.0.0.1", ["127.0.0.1"]),
        )
        meta = await srv.start()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(
                    f"ws://127.0.0.1:{meta['http_port']}/ws?token=adv-tok"
                ) as ws:
                    _ = await ws.receive_json()
                    await ws.send_json({"type": "mouse_button", "button": "bad_btn", "action": "down"})
                    await ws.send_json({"type": "wheel", "dy": 999999, "dx": 0})
                    await ws.send_json({"type": "text", "text": "A" * 10000})
                    await ws.send_json({"type": "config", "data": {"sensitivity": 999999}})
                    await ws.send_json({"type": "ping"})
                    pong = await ws.receive_json()
                    assert pong["type"] == "pong"
            assert srv.processor._pressed_buttons == set()
            assert srv.processor.config.sensitivity == 4000.0
            assert ("wheel", 2400) in recorded
            assert ("text_len", 4096) in recorded
        finally:
            await srv.stop()

    asyncio.run(_ws_adversarial())


def test_config_sanitization_ws_exception_resilience_and_runtime_cleanup(tmp_path: Path) -> None:
    """校验配置文件越界钳位、安全桌面注入异常不断连、以及独立进程元数据兜底清理。"""

    # 0. 验证独立 air_mouse_config 加载默认配置及服务端零 toolbox 反向耦合
    default_am_cfg = air_mouse_config.load_air_mouse_config()
    assert default_am_cfg.get("transport_mode") == "dual"
    assert default_am_cfg.get("bind_host") == "auto"
    for py_path in SERVER_DIR.glob("*.py"):
        py_src = py_path.read_text(encoding="utf-8")
        for forbidden in ("toolbox_core", "common_config", "toolbox_app"):
            assert forbidden not in py_src, f"{py_path.name} 存在对工具盒的非法依赖: {forbidden}"

    # 1. 非法/越界配置加载必须钳位在安全区间
    cfg = air_mouse_server.build_config_from_dict(
        {
            "air_mouse": {
                "sensitivity": -500,
                "touch_sensitivity": "not-a-number",
                "min_cutoff": 999.0,
                "beta": float("nan"),
                "invert_x": True,
            }
        }
    )
    assert cfg.sensitivity == 100.0
    assert cfg.touch_sensitivity == 1.4
    assert cfg.min_cutoff == 10.0
    assert cfg.beta == 0.02
    assert cfg.invert_x is True

    # 2. app.js 防御契约校验
    app_js = (SERVER_DIR / "air_mouse_web" / "app.js").read_text(encoding="utf-8")
    assert "if (state.isComposing) return;" in app_js
    assert "btn-go-https" in app_js

    # 3. 注入器抛出 RuntimeError（模拟 Secure Desktop）不得震断 WS 会话
    class _CrashInj(win_input.WinInputInjector):
        def __init__(self) -> None:
            super().__init__(send_fn=lambda items: len(items))

        def move_center(self) -> None:
            raise RuntimeError("Secure Desktop blocked SendInput")

    async def _ws_survives_error() -> None:
        srv = air_mouse_server.AirMouseService(
            host="127.0.0.1",
            http_port=0,
            https_port=0,
            udp_port=0,
            enable_tls=False,
            cert_dir=tmp_path / "certs",
            runtime_file=tmp_path / "rt.json",
            pid_file=tmp_path / "pid.json",
            token="res-tok",
            injector=_CrashInj(),
            lan_ips=("127.0.0.1", ["127.0.0.1"]),
        )
        meta = await srv.start()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(
                    f"ws://127.0.0.1:{meta['http_port']}/ws?token=res-tok"
                ) as ws:
                    _ = await ws.receive_json()
                    await ws.send_json({"type": "recenter"})
                    await ws.send_json({"type": "ping"})
                    pong = await ws.receive_json()
                    assert pong["type"] == "pong"
        finally:
            await srv.stop()

    asyncio.run(_ws_survives_error())

    # 4. 核验 stop_service_by_pid 在仅剩 runtime_file 时可兜底终止并清理元数据
    import subprocess

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
    rt_file = tmp_path / "air_mouse_runtime.json"
    pid_file = tmp_path / "air_mouse_pid.json"
    rt_file.write_text(json.dumps({"pid": proc.pid}), encoding="utf-8")
    try:
        stopped = air_mouse_config.stop_service_by_pid(
            pid_file=pid_file, runtime_file=rt_file
        )
        assert stopped is True
        assert not rt_file.exists()
    finally:
        if proc.poll() is None:
            proc.kill()


def test_campus_network_security_and_hotspot_binding(tmp_path: Path) -> None:
    """验证校园网安全加固：拒绝 ws:// 明文、支持 Authorization Header、自动单网卡/热点隔离、蓝牙模式 0 网口。"""
    import hashlib

    # 1. Windows 移动热点识别与 select_safe_bind_host 绝不默认绑 0.0.0.0
    sample_ipconfig = """
Wireless LAN adapter WLAN:
   IPv4 Address. . . . . . . . . . . : 10.22.33.44
   Default Gateway . . . . . . . . . : 10.22.0.1

Wireless LAN adapter Local Area Connection* 10:
   IPv4 Address. . . . . . . . . . . : 192.168.137.1
   Default Gateway . . . . . . . . . :
"""
    hotspots = air_mouse_tls.detect_windows_hotspot_ips(sample_ipconfig)
    assert hotspots == ["192.168.137.1"]

    b_host, adv_ip, note = air_mouse_tls.select_safe_bind_host(
        "auto", "10.22.33.44", ["10.22.33.44", "192.168.137.1"], hotspot_ips=hotspots
    )
    assert b_host == "192.168.137.1" and adv_ip == "192.168.137.1"
    assert "移动热点" in note

    b_host2, adv_ip2, note2 = air_mouse_tls.select_safe_bind_host(
        "auto", "10.22.33.44", ["10.22.33.44"], hotspot_ips=[]
    )
    assert b_host2 == "10.22.33.44" and adv_ip2 == "10.22.33.44"
    assert b_host2 != "0.0.0.0" and "单一网卡" in note2

    # 2. 服务端启用 TLS 时拒绝明文 ws:// (426)，强制 wss:// + Authorization Header 鉴权 + 证书指纹一致
    async def _verify_tls_and_modes() -> None:
        inj = win_input.WinInputInjector(send_fn=lambda items: len(items))
        srv = air_mouse_server.AirMouseService(
            host="127.0.0.1",
            http_port=0,
            https_port=0,
            udp_port=0,
            enable_tls=True,
            transport_mode="wifi",
            allow_insecure_ws=False,
            enable_bluetooth=False,
            cert_dir=tmp_path / "certs",
            runtime_file=tmp_path / "rt.json",
            pid_file=tmp_path / "pid.json",
            token="campus-secret-token",
            injector=inj,
            lan_ips=("127.0.0.1", ["127.0.0.1"]),
        )
        meta = await srv.start()
        try:
            leaf_der = ssl.PEM_cert_to_DER_cert(
                srv.cert_bundle.server_cert_pem.read_text(encoding="utf-8")
            )
            expected_fp = hashlib.sha256(leaf_der).hexdigest().lower()
            assert meta["cert_sha256"] == expected_fp
            assert len(expected_fp) == 64

            async with aiohttp.ClientSession() as session:
                with pytest.raises(aiohttp.WSServerHandshakeError) as exc_ws:
                    await session.ws_connect(
                        f"ws://127.0.0.1:{meta['http_port']}/ws",
                        headers={"Authorization": "Bearer campus-secret-token"},
                    )
                assert exc_ws.value.status == 426

                client_ssl = ssl.create_default_context(cafile=str(srv.cert_bundle.ca_cert_pem))
                async with session.ws_connect(
                    f"wss://127.0.0.1:{meta['https_port']}/ws",
                    headers={"Authorization": "Bearer campus-secret-token"},
                    ssl=client_ssl,
                ) as ws:
                    cfg_msg = await ws.receive_json()
                    assert cfg_msg["type"] == "config"
                    await ws.send_json({"type": "ping"})
                    assert (await ws.receive_json())["type"] == "pong"
        finally:
            await srv.stop()

        # 3. 纯蓝牙模式下不绑定任何 HTTP/HTTPS/UDP 网络端口
        bt_srv = air_mouse_server.AirMouseService(
            host="auto",
            transport_mode="bluetooth",
            enable_bluetooth=False,
            cert_dir=tmp_path / "bt_certs",
            runtime_file=tmp_path / "bt_rt.json",
            pid_file=tmp_path / "bt_pid.json",
            injector=inj,
            lan_ips=("127.0.0.1", ["127.0.0.1"]),
        )
        bt_meta = await bt_srv.start()
        try:
            assert bt_meta["http_port"] == 0
            assert bt_meta["https_port"] == 0
            assert bt_meta["udp_port"] == 0
            assert bt_meta["pair_url"].startswith("bt://")
        finally:
            await bt_srv.stop()

    asyncio.run(_verify_tls_and_modes())


def test_bluetooth_rfcomm_codec_structs_and_service_dispatch(tmp_path: Path) -> None:
    """校验 Windows SOCKADDR_BTH 内存打包大小、蓝牙分帧重组及指令闭环。"""
    # 1. Windows 64 位 SOCKADDR_BTH 必须严格为 30 字节（_pack_ = 1）
    assert ctypes.sizeof(air_mouse_bt.SOCKADDR_BTH) == 30
    assert air_mouse_bt.format_bt_mac(0x112233445566) == "11:22:33:44:55:66"
    assert air_mouse_bt.parse_bt_mac_u64("AA:BB:CC:DD:EE:FF") == 0xAABBCCDDEEFF

    # 2. 分帧编解码 + 逐字节半包/双帧粘包解码
    imu_body = air_mouse_engine.IMU_BODY_STRUCT.pack(
        7,
        air_mouse_engine.FLAG_CLUTCH_ACTIVE,
        0.25,
        -0.5,
        1.25,
        0.0,
        9.8,
        0.0,
        83,
    )
    f_imu = air_mouse_bt.encode_bt_frame(air_mouse_bt.FRAME_IMU, imu_body)
    f_json = air_mouse_bt.encode_bt_json({"type": "text", "text": "蓝牙直传测试"})
    combined = f_imu + f_json

    dec = air_mouse_bt.BluetoothFrameDecoder()
    parsed: list[tuple[int, bytes]] = []
    for i in range(len(combined)):
        parsed.extend(dec.feed(combined[i : i + 1]))
    assert len(parsed) == 2
    assert parsed[0][0] == air_mouse_bt.FRAME_IMU
    assert parsed[1][0] == air_mouse_bt.FRAME_JSON

    # 非法帧类型必须清空缓存并拒绝
    with pytest.raises(ValueError):
        dec.feed(b"\x99\x04\x00test")

    # 3. 与 AirMouseService 状态闭环联动：蓝牙帧驱动移动、左键按住、中文直输及断连兜底释键
    events: list[tuple[str, Any]] = []

    class _BtSpyInjector(win_input.WinInputInjector):
        def __init__(self) -> None:
            super().__init__(send_fn=lambda items: len(items))

        def move_relative(self, dx: int, dy: int) -> None:
            events.append(("move", (dx, dy)))

        def send_text(self, text: str) -> None:
            events.append(("text", text))

        def mouse_button(self, button: str, action: str) -> None:
            if action == "down":
                self._pressed_buttons.add(button)
            elif action == "up":
                self._pressed_buttons.discard(button)
            events.append(("button", (button, action)))

        def release_all_buttons(self) -> None:
            if self._pressed_buttons:
                events.append(("release_all", tuple(sorted(self._pressed_buttons))))
                self._pressed_buttons.clear()

    srv = air_mouse_server.AirMouseService(
        host="127.0.0.1",
        transport_mode="bluetooth",
        enable_bluetooth=False,
        cert_dir=tmp_path / "certs",
        runtime_file=tmp_path / "rt.json",
        pid_file=tmp_path / "pid.json",
        injector=_BtSpyInjector(),
        lan_ips=("127.0.0.1", ["127.0.0.1"]),
    )
    srv.handle_bt_imu_body(
        air_mouse_engine.IMU_BODY_STRUCT.pack(
            1, air_mouse_engine.FLAG_CLUTCH_ACTIVE, 0.0, 0.0, -1.2, 0.0, 0.0, 9.8, 160
        )
    )
    assert any(k == "move" and v[0] > 0 for k, v in events)

    srv.dispatch_control_payload({"type": "mouse_button", "button": "left", "action": "down"})
    srv.dispatch_control_payload({"type": "text", "text": "蓝牙校园网隔离测试"})
    assert srv.dispatch_control_payload({"type": "ping"}) == {"type": "pong"}
    srv._release_if_no_active_clients()
    assert ("text", "蓝牙校园网隔离测试") in events
    assert ("release_all", ("left",)) in events


def test_cli_pairing_json_and_stop_contracts(monkeypatch: Any, capsys: Any) -> None:
    """校验 --pairing-json 与 --stop 黑盒 CLI 契约输出稳定，供外部宿主（如工具盒）安全引用。"""
    monkeypatch.setattr(air_mouse_config, "read_runtime_metadata", lambda: None)
    assert air_mouse_server.main(["--pairing-json"]) == 0
    out_idle = json.loads(capsys.readouterr().out.strip())
    assert out_idle == {"running": False}

    fake_meta = {
        "pid": 12345,
        "transport_mode": "dual",
        "bind_host": "192.168.137.1",
        "security_note": "仅绑定移动热点 192.168.137.1",
        "cert_sha256": "a" * 64,
        "lan_ip": "192.168.137.1",
        "http_port": 8764,
        "https_port": 8765,
        "udp_port": 8766,
        "tls_enabled": True,
        "bt_enabled": True,
        "bt_available": False,
        "bt_status": "adapter_off",
        "bt_message": "未检测到已开启的本机蓝牙",
        "bt_mac": "",
        "bt_name": "",
        "bt_channel": 0,
        "pair_url": "https://192.168.137.1:8765/?token=abc&hp=8764&up=8766&sp=8765&fp=" + ("a" * 64),
        "http_pair_url": "",
        "setup_url": "http://192.168.137.1:8764/setup?token=abc",
    }
    monkeypatch.setattr(air_mouse_config, "read_runtime_metadata", lambda: fake_meta)
    assert air_mouse_server.main(["--pairing-json"]) == 0
    out_live = json.loads(capsys.readouterr().out.strip())
    assert out_live["running"] is True
    assert out_live["pid"] == 12345
    assert out_live["cert_sha256"] == "a" * 64
    assert out_live["pair_qr_data_uri"].startswith("data:image/png;base64,")
    assert out_live["setup_qr_data_uri"].startswith("data:image/png;base64,")

    monkeypatch.setattr(air_mouse_config, "stop_service_by_pid", lambda: True)
    assert air_mouse_server.main(["--stop"]) == 0
    out_stop = json.loads(capsys.readouterr().out.strip())
    assert out_stop == {"stopped": True}


def test_port_conflict_preserves_live_owner_runtime_file(tmp_path: Path) -> None:
    """撞端口失败回滚时，绝不能误删仍在健康运行的另一个飞鼠实例的 runtime 与 pid 文件。"""
    import subprocess

    owner_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
    occupier = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    occupier.bind(("127.0.0.1", 0))
    occupier.listen(1)
    busy_port = occupier.getsockname()[1]

    rt_file = tmp_path / "air_mouse_runtime.json"
    pid_file = tmp_path / "air_mouse_pid.json"
    rt_file.write_text(json.dumps({"pid": owner_proc.pid, "transport_mode": "dual"}), encoding="utf-8")
    pid_file.write_text(json.dumps({"pid": owner_proc.pid}), encoding="utf-8")

    async def _run_conflict() -> None:
        srv = air_mouse_server.AirMouseService(
            host="127.0.0.1",
            http_port=busy_port,
            https_port=0,
            udp_port=0,
            enable_tls=False,
            transport_mode="wifi",
            enable_bluetooth=False,
            cert_dir=tmp_path / "certs",
            runtime_file=rt_file,
            pid_file=pid_file,
            injector=win_input.WinInputInjector(send_fn=lambda items: len(items)),
            lan_ips=("127.0.0.1", ["127.0.0.1"]),
        )
        with pytest.raises(OSError):
            await srv.start()

    try:
        asyncio.run(_run_conflict())
        assert rt_file.is_file(), "端口冲突不得误删其他存活实例的 air_mouse_runtime.json"
        assert pid_file.is_file(), "端口冲突不得误删其他存活实例的 air_mouse_pid.json"
        assert json.loads(rt_file.read_text(encoding="utf-8"))["pid"] == owner_proc.pid
        assert json.loads(pid_file.read_text(encoding="utf-8"))["pid"] == owner_proc.pid
        assert "--replace" in (air_mouse_server._THIS_DIR / "air_mouse_server.py").read_text(encoding="utf-8")
    finally:
        occupier.close()
        if owner_proc.poll() is None:
            owner_proc.kill()
            owner_proc.wait(timeout=3)


def test_security_audit_hardening_regression(tmp_path: Path) -> None:
    """回归覆盖全仓审计 P0/P1 安全与操作逻辑修复：UDP窗口/来源校验、蓝牙Token握手、TLS防降级与畸形JSON拒收。"""
    key = b"audit-replay-key-32bytes-padding"
    rw = air_mouse_engine.ReplayWindow()
    p1 = air_mouse_engine.pack_imu_packet(1, air_mouse_engine.FLAG_CLUTCH_ACTIVE, 0.0, 0.0, -0.5, 0.0, 0.0, 9.8, 0.01, key)
    p3 = air_mouse_engine.pack_imu_packet(3, air_mouse_engine.FLAG_CLUTCH_ACTIVE, 0.0, 0.0, -0.5, 0.0, 0.0, 9.8, 0.01, key)
    p2 = air_mouse_engine.pack_imu_packet(2, air_mouse_engine.FLAG_CLUTCH_ACTIVE, 0.0, 0.0, -0.5, 0.0, 0.0, 9.8, 0.01, key)
    assert air_mouse_engine.unpack_and_verify_imu_packet(p1, key, replay_window=rw) is not None
    assert air_mouse_engine.unpack_and_verify_imu_packet(p3, key, replay_window=rw) is not None
    assert air_mouse_engine.unpack_and_verify_imu_packet(p2, key, replay_window=rw) is not None
    assert air_mouse_engine.unpack_and_verify_imu_packet(p2, key, replay_window=rw) is None

    # uint32 回绕测试
    rw_wrap = air_mouse_engine.ReplayWindow()
    p_max = air_mouse_engine.pack_imu_packet(0xFFFFFFFF, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 9.8, 0.01, key)
    p_zero = air_mouse_engine.pack_imu_packet(0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 9.8, 0.01, key)
    assert air_mouse_engine.unpack_and_verify_imu_packet(p_max, key, replay_window=rw_wrap) is not None
    assert air_mouse_engine.unpack_and_verify_imu_packet(p_zero, key, replay_window=rw_wrap) is not None

    # 蓝牙 HEARTBEAT 非零载荷必须被 Decoder 拒收
    dec = air_mouse_bt.BluetoothFrameDecoder()
    with pytest.raises(ValueError):
        dec.feed(bytes([air_mouse_bt.FRAME_PING, 1, 0, 0x41]))

    # accel_power 负值钳位防止 ZeroDivisionError，text:null 与 NaN touch_move 不崩不暴冲
    cfg = air_mouse_server.build_config_from_dict({"accel_power": -5.0, "free_mode": "false"})
    assert cfg.accel_power == 0.1
    assert cfg.free_mode is False

    moves: list[tuple[int, int]] = []
    texts: list[str] = []

    class _AuditInj(win_input.WinInputInjector):
        def __init__(self) -> None:
            super().__init__(send_fn=lambda items: len(items))

        def move_relative(self, dx: int, dy: int) -> None:
            moves.append((dx, dy))

        def send_text(self, text: str) -> None:
            texts.append(text)

    srv = air_mouse_server.AirMouseService(
        host="127.0.0.1",
        transport_mode="wifi",
        enable_tls=True,
        allow_insecure_ws=False,
        enable_bluetooth=False,
        cert_dir=tmp_path / "certs",
        runtime_file=tmp_path / "rt.json",
        pid_file=tmp_path / "pid.json",
        injector=_AuditInj(),
        lan_ips=("127.0.0.1", ["127.0.0.1"]),
    )
    srv.dispatch_control_payload({"type": "touch_move", "dx": float("nan"), "dy": 5.0})
    srv.dispatch_control_payload({"type": "text", "text": None})
    assert moves == []
    assert texts == []
    assert srv.is_udp_peer_authorized("192.168.1.99") is False

    # 缺失 cryptography 时，enable_tls=True + allow_insecure_ws=False 禁止降级启动
    orig_ensure = air_mouse_server.ensure_local_certs
    try:
        air_mouse_server.ensure_local_certs = lambda *_a, **_kw: None  # type: ignore[assignment]
        with pytest.raises(RuntimeError):
            asyncio.run(srv.start())
    finally:
        air_mouse_server.ensure_local_certs = orig_ensure  # type: ignore[assignment]

    # 蓝牙服务端强制应用层 Token 鉴权（错 Token 收 auth_error，正确 Token 放行）
    class _FakeBtSock:
        def __init__(self, incoming: list[bytes]) -> None:
            self._incoming = list(incoming)
            self.sent = bytearray()
            self.closed = False

        def settimeout(self, _t: float) -> None:
            pass

        def recv(self, _n: int) -> bytes:
            if self._incoming:
                return self._incoming.pop(0)
            return b""

        def sendall(self, data: bytes) -> None:
            self.sent.extend(data)

        def close(self) -> None:
            self.closed = True

    bt_cmds: list[dict[str, Any]] = []
    bt_srv = air_mouse_bt.BluetoothRfcommServer(
        auth_token="bt-secret-42",
        require_auth=True,
        on_imu_body=lambda _b: None,
        on_json_message=lambda p: bt_cmds.append(p) or None,
        on_client_connected=lambda: {"type": "config", "data": {}},
        on_client_disconnected=lambda: None,
    )
    bad_sock = _FakeBtSock([
        air_mouse_bt.encode_bt_json({"type": "text", "text": "未认证偷袭"}),
        air_mouse_bt.encode_bt_json({"type": "auth", "token": "wrong"}),
    ])
    bt_srv._handle_client_session(bad_sock)  # type: ignore[arg-type]
    assert bt_cmds == []
    assert b"auth_error" in bytes(bad_sock.sent)

    good_sock = _FakeBtSock([
        air_mouse_bt.encode_bt_json({"type": "auth", "token": "bt-secret-42"}),
        air_mouse_bt.encode_bt_json({"type": "text", "text": "合法放行"}),
    ])
    bt_srv._handle_client_session(good_sock)  # type: ignore[arg-type]
    assert any(c.get("text") == "合法放行" for c in bt_cmds)

    # 多客户端并发时，单端断开必须精确释放其持有的左键而不影响其他在线客户端
    multi_events: list[tuple[str, Any]] = []

    class _MultiSpyInj(win_input.WinInputInjector):
        def __init__(self) -> None:
            super().__init__(send_fn=lambda items: len(items))

        def mouse_button(self, button: str, action: str) -> None:
            multi_events.append((button, action))

    m_srv = air_mouse_server.AirMouseService(
        host="127.0.0.1",
        enable_tls=False,
        enable_bluetooth=False,
        cert_dir=tmp_path / "m_certs",
        runtime_file=tmp_path / "m_rt.json",
        pid_file=tmp_path / "m_pid.json",
        injector=_MultiSpyInj(),
        lan_ips=("127.0.0.1", ["127.0.0.1"]),
    )
    m_srv._active_ws.add(object())  # type: ignore[arg-type]
    m_srv.dispatch_control_payload({"type": "mouse_button", "button": "left", "action": "down"}, client_id="ws:1")
    m_srv._release_client_buttons("ws:1")
    assert ("left", "up") in multi_events
