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

ROOT_DIR = Path(__file__).resolve().parent.parent
PYTHON_DIR = ROOT_DIR / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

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
