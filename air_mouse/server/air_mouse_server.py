"""ConvenientBox 手机空中飞鼠与无线键鼠统一 PC 服务端。

支持三通道协同：
1. HTTP 端口 (默认 8764)：iPhone 首次下载信任本地 Root CA 引导页 (/setup, /ca.crt) 与免证书基础触控键盘
2. HTTPS/WSS 端口 (默认 8765)：iOS Safari 解锁 60Hz 陀螺仪、双端统一控制指令与中文 UTF-8 直输
3. UDP 端口 (默认 8766)：供原生客户端传输 120Hz 紧凑 39 字节二进制 IMU 数据流
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from dataclasses import asdict
import hashlib
import hmac
import io
import json
import math
import os
from pathlib import Path
import secrets
import signal
import sys
import threading
import time
from typing import Any
from urllib.parse import quote, urlparse

from aiohttp import WSMsgType, web

# 确保从任意工作目录启动都能导入同级模块
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

import air_mouse_config  # noqa: E402
from air_mouse_bt import (  # noqa: E402
    AIR_MOUSE_BT_UUID,
    BluetoothRfcommServer,
    unpack_bt_imu_body,
)
from air_mouse_engine import (  # noqa: E402
    FLAG_CLUTCH_ACTIVE,
    FLAG_FREE_MODE,
    FLAG_IOS_COORD,
    VALID_MOUSE_BUTTONS,
    AirMouseConfig,
    AirMouseProcessor,
    ReplayWindow,
    unpack_and_verify_imu_packet,
)
from air_mouse_tls import (  # noqa: E402
    CertBundle,
    _run_ipconfig_text,
    detect_active_windows_hotspot_ips,
    detect_lan_ips,
    ensure_local_certs,
    select_safe_bind_host,
)
from win_input import WinInputInjector  # noqa: E402


WEB_ROOT = _THIS_DIR / "air_mouse_web"
DEFAULT_CERT_DIR = air_mouse_config.DEFAULT_CERT_DIR
RUNTIME_META_FILE = air_mouse_config.RUNTIME_META_FILE

MAX_WS_CLIENTS = 8
MAX_WS_MSG_BYTES = 65536
MAX_TEXT_LEN = 4096


def build_qr_data_uri(content: str, *, box_size: int = 6, border: int = 2) -> str:
    """生成离线 PNG Base64 Data URI 二维码，供桌面控制中心直接渲染。"""
    import qrcode

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=border,
    )
    qr.add_data(content)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0b1020", back_color="#ffffff")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def render_qr_ascii(content: str) -> str:
    """生成适合终端直接打印的紧凑字符二维码。"""
    import qrcode

    qr = qrcode.QRCode(border=1)
    qr.add_data(content)
    qr.make(fit=True)
    buf = io.StringIO()
    qr.print_ascii(out=buf, invert=True)
    return buf.getvalue()


def _parse_strict_bool(value: Any, *, default: bool | None = None) -> bool | None:
    """严格解析布尔值，防止字符串 "false" / "0" 被 Python bool() 误转为 True。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off", ""):
            return False
    return default


def _reject_nonstandard_json_constant(const: str) -> Any:
    raise ValueError(f"拒绝非标准 JSON 常量: {const}")


def build_config_from_dict(raw_cfg: dict[str, Any]) -> AirMouseConfig:
    """从配置字典提取经过有限性与范围钳位后的 AirMouseConfig 实例（兼容扁平与嵌套格式）。"""
    am = air_mouse_config._unwrap_air_mouse_section(raw_cfg) if isinstance(raw_cfg, dict) else {}
    proc = AirMouseProcessor(AirMouseConfig())
    updates: dict[str, float | bool] = {}
    float_fields = (
        "sensitivity",
        "min_cutoff",
        "beta",
        "d_cutoff",
        "deadzone_rad",
        "accel_base",
        "accel_extra",
        "accel_v0",
        "accel_v1",
        "accel_power",
        "bias_still_rad",
        "bias_still_ms",
        "bias_ema_alpha",
        "click_freeze_ms",
        "rollback_window_ms",
        "drag_unlock_deg",
        "release_damp_ms",
        "touch_sensitivity",
    )
    for field_name in float_fields:
        if field_name in am:
            try:
                updates[field_name] = float(am[field_name])
            except (ValueError, TypeError, OverflowError):
                pass
    for bool_name in ("invert_x", "invert_y", "free_mode"):
        if bool_name in am:
            parsed_b = _parse_strict_bool(am[bool_name])
            if parsed_b is not None:
                updates[bool_name] = parsed_b
    if updates:
        proc.update_config(**updates)
    return proc.config


class _UdpImuProtocol(asyncio.DatagramProtocol):
    """处理 120Hz UDP 二进制 IMU 帧的异步数据报协议（严格窗口防重放 + 来源认证保护）。"""

    MAX_TRACKED_PEERS = 32

    def __init__(self, service: "AirMouseService") -> None:
        self._service = service
        self._replay_by_peer: dict[str, ReplayWindow] = {}

    def reset_peer(self, peer_ip: str | None) -> None:
        """新 WSS 会话建立时重新初始化该已认证客户端的防重放滑动窗口。"""
        if peer_ip:
            self._replay_by_peer[peer_ip] = ReplayWindow()
            if len(self._replay_by_peer) > self.MAX_TRACKED_PEERS:
                oldest = min(self._replay_by_peer, key=lambda k: self._replay_by_peer[k].last_seen_ts)
                if oldest != peer_ip:
                    self._replay_by_peer.pop(oldest, None)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            peer_ip = addr[0]
            if not self._service.is_udp_peer_authorized(peer_ip):
                return
            window = self._replay_by_peer.get(peer_ip)
            if window is None:
                if len(self._replay_by_peer) >= self.MAX_TRACKED_PEERS:
                    oldest = min(self._replay_by_peer, key=lambda k: self._replay_by_peer[k].last_seen_ts)
                    self._replay_by_peer.pop(oldest, None)
                window = ReplayWindow()
                self._replay_by_peer[peer_ip] = window

            now = time.monotonic()
            parsed = unpack_and_verify_imu_packet(
                data,
                self._service.session_key,
                replay_window=window,
            )
            if parsed is None:
                return
            _seq, flags, gx, gy, gz, grav_x, grav_y, grav_z, dt = parsed

            clutch = bool(flags & FLAG_CLUTCH_ACTIVE)
            is_ios = bool(flags & FLAG_IOS_COORD)
            self._service.processor.config.free_mode = bool(flags & FLAG_FREE_MODE)
            dx, dy = self._service.processor.process_imu(
                gx,
                gy,
                gz,
                grav_x,
                grav_y,
                grav_z,
                dt,
                clutch_active=clutch,
                is_ios_coord=is_ios,
                now=now,
            )
            if dx or dy:
                self._service.injector.move_relative(dx, dy)
        except Exception:
            pass


class AirMouseService:
    """集蓝牙 RFCOMM 直连、HTTPS/WSS 证书钉扎控制、UDP 传感器流于一体的安全飞鼠服务。"""

    def __init__(
        self,
        *,
        host: str = "auto",
        http_port: int = 8764,
        https_port: int = 8765,
        udp_port: int = 8766,
        enable_tls: bool = True,
        transport_mode: str = "dual",
        allow_insecure_ws: bool = False,
        enable_bluetooth: bool | None = None,
        cert_dir: Path | None = None,
        runtime_file: Path | None = None,
        pid_file: Path | None = None,
        token: str | None = None,
        config: AirMouseConfig | None = None,
        injector: WinInputInjector | None = None,
        lan_ips: tuple[str, list[str]] | None = None,
    ) -> None:
        normalized_mode = str(transport_mode or "dual").strip().lower()
        if normalized_mode not in ("dual", "bluetooth", "wifi"):
            normalized_mode = "dual"
        self.transport_mode = normalized_mode
        self.allow_insecure_ws = bool(allow_insecure_ws)
        self.enable_bluetooth = (
            (normalized_mode in ("dual", "bluetooth"))
            if enable_bluetooth is None
            else bool(enable_bluetooth)
        )
        self.requested_host = str(host or "auto")
        self.requested_http_port = int(http_port)
        self.requested_https_port = int(https_port)
        self.requested_udp_port = int(udp_port)
        self.enable_tls = bool(enable_tls)
        self.cert_dir = Path(cert_dir) if cert_dir else DEFAULT_CERT_DIR
        self.runtime_file = Path(runtime_file) if runtime_file else RUNTIME_META_FILE
        self.pid_file = pid_file

        self.token = token or secrets.token_urlsafe(24)
        self.session_key = hashlib.sha256(self.token.encode("utf-8")).digest()
        self.processor = AirMouseProcessor(config or AirMouseConfig())
        self.injector = injector or WinInputInjector()

        if lan_ips is not None:
            detected_primary, detected_all = lan_ips
            hotspot_ips: list[str] = []
        else:
            ipcfg_text = _run_ipconfig_text()
            detected_primary, detected_all = detect_lan_ips(ipconfig_text=ipcfg_text)
            hotspot_ips = detect_active_windows_hotspot_ips(ipconfig_text=ipcfg_text)

        merged_ips: list[str] = []
        for ip_item in (*hotspot_ips, detected_primary, *detected_all):
            s = str(ip_item).strip()
            if s and s not in merged_ips:
                merged_ips.append(s)

        self.bind_host, self.primary_ip, self.security_note = select_safe_bind_host(
            self.requested_host,
            detected_primary,
            merged_ips,
            hotspot_ips=hotspot_ips,
        )
        if self.primary_ip and self.primary_ip not in merged_ips:
            merged_ips.insert(0, self.primary_ip)
        self.all_lan_ips = merged_ips or ["127.0.0.1"]

        self.cert_bundle: CertBundle | None = None
        self.bound_http_port = 0
        self.bound_https_port = 0
        self.bound_udp_port = 0

        self._loop: asyncio.AbstractEventLoop | None = None
        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None
        self._udp_transport: asyncio.DatagramTransport | None = None
        self._udp_protocol: _UdpImuProtocol | None = None
        self._active_ws: set[web.WebSocketResponse] = set()
        self._authed_udp_peers: dict[str, float] = {}
        self._auth_failures: dict[str, tuple[int, float]] = {}
        self._client_buttons: dict[str, set[str]] = {}
        self._bt_server: BluetoothRfcommServer | None = None
        self._bt_snapshot: dict[str, Any] = {
            "bt_available": False,
            "bt_status": "disabled" if not self.enable_bluetooth else "stopped",
            "bt_message": "蓝牙通道未启用" if not self.enable_bluetooth else "尚未启动",
            "bt_mac": "",
            "bt_name": "",
            "bt_channel": 0,
            "bt_uuid": AIR_MOUSE_BT_UUID,
            "bt_sdp": False,
        }

    def _build_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/setup", self._handle_index)
        app.router.add_get("/styles.css", self._handle_static_css)
        app.router.add_get("/app.js", self._handle_static_js)
        app.router.add_get("/manifest.json", self._handle_static_manifest)
        app.router.add_get("/ca.crt", self._handle_ca_cert)
        app.router.add_get("/health", self._handle_health)
        app.router.add_get("/ws", self._handle_ws)
        return app

    async def _serve_web_file(self, filename: str, content_type: str) -> web.Response:
        target = WEB_ROOT / filename
        if not target.is_file():
            return web.Response(status=404, text=f"Missing asset: {filename}")
        return web.Response(
            body=target.read_bytes(),
            content_type=content_type,
            charset="utf-8",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": (
                    "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "script-src 'self'; connect-src 'self' wss: ws:; img-src 'self' data:"
                ),
            },
        )

    async def _handle_index(self, _request: web.Request) -> web.Response:
        return await self._serve_web_file("index.html", "text/html")

    async def _handle_static_css(self, _request: web.Request) -> web.Response:
        return await self._serve_web_file("styles.css", "text/css")

    async def _handle_static_js(self, _request: web.Request) -> web.Response:
        return await self._serve_web_file("app.js", "application/javascript")

    async def _handle_static_manifest(self, _request: web.Request) -> web.Response:
        return await self._serve_web_file("manifest.json", "application/manifest+json")

    async def _handle_ca_cert(self, _request: web.Request) -> web.Response:
        if self.cert_bundle is None or not self.cert_bundle.ca_cert_der.is_file():
            return web.Response(status=404, text="TLS 证书未启用或尚未生成")
        return web.Response(
            body=self.cert_bundle.ca_cert_der.read_bytes(),
            content_type="application/x-x509-ca-cert",
            headers={
                "Content-Disposition": 'attachment; filename="ConvenientBox-AirMouse-CA.crt"',
                "Cache-Control": "no-store",
            },
        )

    async def _handle_health(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "transport_mode": self.transport_mode,
                "tls_enabled": self.cert_bundle is not None,
                "wss_required": (self.enable_tls and not self.allow_insecure_ws)
                or (self.cert_bundle is not None and not self.allow_insecure_ws),
                "cert_sha256": self.cert_bundle.server_cert_sha256 if self.cert_bundle else "",
                "http_port": self.bound_http_port,
                "https_port": self.bound_https_port,
                "udp_port": self.bound_udp_port,
                "bt_available": bool(self._bt_snapshot.get("bt_available", False)),
            },
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
            },
        )

    @staticmethod
    def _extract_ws_token(request: web.Request) -> str:
        """优先从 Authorization: Bearer 请求头读取 Token（避免 URL 明文暴露），兼顾查询参数。"""
        auth_header = request.headers.get("Authorization", "").strip()
        if auth_header.lower().startswith("bearer "):
            bearer = auth_header[7:].strip()
            if bearer:
                return bearer
        return request.query.get("token", "").strip()

    def _build_initial_config_message(self) -> dict[str, Any]:
        return {
            "type": "config",
            "data": {
                "sensitivity": self.processor.config.sensitivity,
                "touch_sensitivity": self.processor.config.touch_sensitivity,
                "free_mode": self.processor.config.free_mode,
                "invert_x": self.processor.config.invert_x,
                "invert_y": self.processor.config.invert_y,
            },
        }

    def is_udp_peer_authorized(self, peer_ip: str) -> bool:
        """强制 TLS 模式下校验 UDP 源 IP 是否已完成 WSS 令牌鉴权，防局域网第三方注入与重放。"""
        if not self.enable_tls or self.allow_insecure_ws:
            return True
        return peer_ip in self._authed_udp_peers

    def _register_authed_udp_peer(self, peer_ip: str) -> None:
        if not peer_ip:
            return
        self._authed_udp_peers[peer_ip] = time.monotonic()
        if len(self._authed_udp_peers) > 32:
            oldest = min(self._authed_udp_peers, key=lambda k: self._authed_udp_peers[k])
            if oldest != peer_ip:
                self._authed_udp_peers.pop(oldest, None)

    def _release_client_buttons(self, client_id: str) -> None:
        """仅释放指定断开客户端按下且不被其他在线客户端共享按住的鼠标键。"""
        held = self._client_buttons.pop(client_id, None)
        bt_active = self._bt_server is not None and self._bt_server.has_active_client
        if not self._active_ws and not bt_active:
            self._release_if_no_active_clients()
            return
        if not held:
            return
        still_held_elsewhere: set[str] = set()
        for other_btns in self._client_buttons.values():
            still_held_elsewhere.update(other_btns)
        for btn in list(held):
            if btn not in still_held_elsewhere:
                try:
                    self.injector.mouse_button(btn, "up")
                except Exception:
                    pass
                self.processor.on_button_up(btn, now=time.monotonic())

    def _release_if_no_active_clients(self) -> None:
        bt_active = self._bt_server is not None and self._bt_server.has_active_client
        if not self._active_ws and not bt_active:
            self._client_buttons.clear()
            self.injector.release_all_buttons()
            self.processor.release_all_buttons()

    def handle_bt_imu_body(self, body: bytes) -> None:
        """处理来自蓝牙 RFCOMM 通道的 31 字节二进制 IMU 帧。"""
        try:
            parsed = unpack_bt_imu_body(body)
            if parsed is None:
                return
            _seq, flags, gx, gy, gz, grav_x, grav_y, grav_z, dt = parsed
            clutch = bool(flags & FLAG_CLUTCH_ACTIVE)
            is_ios = bool(flags & FLAG_IOS_COORD)
            self.processor.config.free_mode = bool(flags & FLAG_FREE_MODE)
            dx, dy = self.processor.process_imu(
                gx,
                gy,
                gz,
                grav_x,
                grav_y,
                grav_z,
                dt,
                clutch_active=clutch,
                is_ios_coord=is_ios,
                now=time.monotonic(),
            )
            if dx or dy:
                self.injector.move_relative(dx, dy)
        except Exception:
            pass

    @staticmethod
    def _is_ws_origin_allowed(request: web.Request) -> bool:
        origin = request.headers.get("Origin", "").strip()
        if not origin:
            return True
        try:
            parsed = urlparse(origin)
            orig_host = (parsed.hostname or "").lower()
            req_host = (request.host.split(":", 1)[0] if "[" not in request.host else request.host.split("]")[0].lstrip("[")).lower()
            return bool(orig_host and orig_host == req_host)
        except Exception:
            return False

    async def _handle_ws(self, request: web.Request) -> web.StreamResponse:
        # 校园网安全加固：未显式允许调试明文时，拒绝一切明文 ws:// 连接（绝不因证书缺失降级）
        if not self.allow_insecure_ws and (self.enable_tls or self.cert_bundle is not None) and not request.secure:
            return web.Response(status=426, text="Upgrade Required: Encrypted WSS required")

        if not self._is_ws_origin_allowed(request):
            return web.Response(status=403, text="Forbidden: origin mismatch")

        peername = request.transport.get_extra_info("peername") if request.transport else None
        peer_ip = str(peername[0]) if peername else (request.remote or "")
        now = time.monotonic()
        fail_cnt, lock_until = self._auth_failures.get(peer_ip, (0, 0.0))
        if lock_until > now:
            return web.Response(status=429, text="Too Many Auth Failures")

        client_token = self._extract_ws_token(request)
        if not client_token or not hmac.compare_digest(client_token, self.token):
            new_cnt = fail_cnt + 1
            new_lock = now + 10.0 if new_cnt >= 10 else 0.0
            self._auth_failures[peer_ip] = (0 if new_cnt >= 10 else new_cnt, new_lock)
            if len(self._auth_failures) > 64:
                self._auth_failures.pop(next(iter(self._auth_failures)), None)
            return web.Response(status=403, text="Forbidden: invalid token")

        self._auth_failures.pop(peer_ip, None)
        if len(self._active_ws) >= MAX_WS_CLIENTS:
            return web.Response(status=429, text="Too Many Clients")

        ws = web.WebSocketResponse(heartbeat=20.0, max_msg_size=MAX_WS_MSG_BYTES)
        await ws.prepare(request)
        client_id = f"ws:{id(ws)}"
        self._active_ws.add(ws)
        self._register_authed_udp_peer(peer_ip)
        if self._udp_protocol is not None:
            self._udp_protocol.reset_peer(peer_ip)

        try:
            await ws.send_json(self._build_initial_config_message())
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        await self._dispatch_ws_message(ws, msg.data, client_id=client_id)
                    except Exception:
                        # 保护性捕获（如焦点处于安全桌面时 Win32 调用偶发失败），不中断会话
                        pass
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self._active_ws.discard(ws)
            self._release_client_buttons(client_id)
        return ws

    async def _dispatch_ws_message(
        self,
        ws: web.WebSocketResponse,
        raw_text: str,
        *,
        client_id: str | None = None,
    ) -> None:
        try:
            payload = json.loads(raw_text, parse_constant=_reject_nonstandard_json_constant)
        except (json.JSONDecodeError, ValueError):
            return
        if not isinstance(payload, dict):
            return
        reply = self.dispatch_control_payload(payload, client_id=client_id)
        if reply is not None:
            await ws.send_json(reply)

    def dispatch_control_payload(
        self,
        payload: dict[str, Any],
        *,
        client_id: str | None = None,
    ) -> dict[str, Any] | None:
        """统一分发 WebSocket 与蓝牙 RFCOMM 控制通道的 JSON 指令。"""

        msg_type = str(payload.get("type", ""))
        now = time.monotonic()

        if msg_type == "imu":
            try:
                clutch_val = _parse_strict_bool(payload.get("clutch", True), default=True)
                ios_val = _parse_strict_bool(payload.get("ios", False), default=False)
                dx, dy = self.processor.process_imu(
                    float(payload.get("gx", 0.0)),
                    float(payload.get("gy", 0.0)),
                    float(payload.get("gz", 0.0)),
                    float(payload.get("grav_x", 0.0)),
                    float(payload.get("grav_y", 0.0)),
                    float(payload.get("grav_z", -9.8)),
                    float(payload.get("dt", 0.016)),
                    clutch_active=bool(clutch_val),
                    is_ios_coord=bool(ios_val),
                    now=now,
                )
            except (ValueError, TypeError, OverflowError):
                return None
            if dx or dy:
                self.injector.move_relative(dx, dy)
            return None

        if msg_type == "touch_move":
            try:
                raw_x = float(payload.get("dx", 0.0))
                raw_y = float(payload.get("dy", 0.0))
                if not (math.isfinite(raw_x) and math.isfinite(raw_y)):
                    return None
                raw_dx = max(-800.0, min(800.0, raw_x))
                raw_dy = max(-800.0, min(800.0, raw_y))
                dx, dy = self.processor.process_touchpad(raw_dx, raw_dy, now=now)
            except (ValueError, TypeError, OverflowError):
                return None
            if dx or dy:
                self.injector.move_relative(dx, dy)
            return None

        if msg_type == "mouse_button":
            button = str(payload.get("button", "left")).strip().lower()
            action = str(payload.get("action", "click")).strip().lower()
            if button not in VALID_MOUSE_BUTTONS or action not in (
                "down",
                "up",
                "click",
                "double_click",
            ):
                return None
            try:
                if action == "down":
                    if client_id is not None:
                        self._client_buttons.setdefault(client_id, set()).add(button)
                    back_dx, back_dy = self.processor.on_button_down(button, now=now)
                    if back_dx or back_dy:
                        self.injector.move_relative(back_dx, back_dy)
                    self.injector.mouse_button(button, "down")
                elif action == "up":
                    if client_id is not None and client_id in self._client_buttons:
                        self._client_buttons[client_id].discard(button)
                    self.injector.mouse_button(button, "up")
                    self.processor.on_button_up(button, now=now)
                elif action in ("click", "double_click"):
                    if client_id is not None and client_id in self._client_buttons:
                        self._client_buttons[client_id].discard(button)
                    back_dx, back_dy = self.processor.on_button_down(button, now=now)
                    if back_dx or back_dy:
                        self.injector.move_relative(back_dx, back_dy)
                    self.injector.mouse_button(button, action)
                    self.processor.on_button_up(button, now=now)
            except ValueError:
                return None
            return None

        if msg_type == "wheel":
            try:
                dy = max(-2400, min(2400, int(payload.get("dy", 0))))
                dx = max(-2400, min(2400, int(payload.get("dx", 0))))
            except (ValueError, TypeError, OverflowError):
                return None
            if dy or dx:
                self.injector.mouse_wheel(dy, dx)
            return None

        if msg_type == "text":
            raw_text = payload.get("text")
            if isinstance(raw_text, str) and raw_text:
                self.injector.send_text(raw_text[:MAX_TEXT_LEN])
            return None

        if msg_type == "key_combo":
            raw_name = payload.get("name")
            if isinstance(raw_name, str) and raw_name:
                try:
                    self.injector.send_key_combo(raw_name)
                except ValueError:
                    pass
            return None

        if msg_type == "recenter":
            self.processor.reset_motion_state()
            self.injector.move_center()
            return None

        if msg_type == "config":
            data = payload.get("data", {})
            if isinstance(data, dict):
                allowed: dict[str, float | bool] = {}
                for k in ("sensitivity", "touch_sensitivity"):
                    if k in data:
                        try:
                            allowed[k] = float(data[k])
                        except (ValueError, TypeError, OverflowError):
                            pass
                for k in ("invert_x", "invert_y", "free_mode"):
                    if k in data:
                        parsed_b = _parse_strict_bool(data[k])
                        if parsed_b is not None:
                            allowed[k] = parsed_b
                if allowed:
                    self.processor.update_config(**allowed)
            return None

        if msg_type == "ping":
            return {"type": "pong"}
        return None

    def build_runtime_metadata(self) -> dict[str, Any]:
        """构建运行时连接信息快照（供 QR 面板、CLI 与双模客户端读取）。"""
        tls_ok = self.cert_bundle is not None and self.bound_https_port > 0
        cert_sha256 = self.cert_bundle.server_cert_sha256 if self.cert_bundle is not None else ""
        bt_mac = str(self._bt_snapshot.get("bt_mac", "") or "")
        bt_name = str(self._bt_snapshot.get("bt_name", "") or "")
        bt_available = bool(self._bt_snapshot.get("bt_available", False))
        wifi_active = self.bound_http_port > 0 or self.bound_https_port > 0

        if wifi_active:
            primary_scheme = "https" if tls_ok else "http"
            primary_port = self.bound_https_port if tls_ok else self.bound_http_port
            query_parts = [
                f"token={quote(self.token, safe='')}",
                f"hp={self.bound_http_port}",
                f"up={self.bound_udp_port}",
            ]
            if tls_ok:
                query_parts.append(f"sp={self.bound_https_port}")
            if cert_sha256:
                query_parts.append(f"fp={cert_sha256}")
            if bt_mac:
                query_parts.append(f"bt={quote(bt_mac, safe='')}")
            pair_url = f"{primary_scheme}://{self.primary_ip}:{primary_port}/?{'&'.join(query_parts)}"
            http_pair_url = (
                ""
                if (tls_ok and not self.allow_insecure_ws)
                else (
                    f"http://{self.primary_ip}:{self.bound_http_port}/"
                    f"?token={quote(self.token, safe='')}&hp={self.bound_http_port}&up={self.bound_udp_port}"
                )
            )
            setup_url = f"http://{self.primary_ip}:{self.bound_http_port}/setup"
        else:
            bt_target = bt_mac.replace(":", "") if bt_mac else "pair"
            bt_query = f"uuid={AIR_MOUSE_BT_UUID}&token={quote(self.token, safe='')}"
            if bt_mac:
                bt_query += f"&bt={quote(bt_mac, safe='')}"
            if bt_name:
                bt_query += f"&name={quote(bt_name, safe='')}"
            pair_url = f"bt://{bt_target}?{bt_query}"
            http_pair_url = ""
            setup_url = ""

        meta: dict[str, Any] = {
            "pid": os.getpid(),
            "transport_mode": self.transport_mode,
            "bind_host": self.bind_host,
            "security_note": self.security_note,
            "allow_insecure_ws": self.allow_insecure_ws,
            "lan_ip": self.primary_ip if wifi_active else "",
            "all_lan_ips": self.all_lan_ips if wifi_active else [],
            "http_port": self.bound_http_port,
            "https_port": self.bound_https_port,
            "udp_port": self.bound_udp_port,
            "tls_enabled": tls_ok,
            "cert_sha256": cert_sha256,
            "bt_enabled": self.enable_bluetooth,
            "bt_available": bt_available,
            "bt_status": self._bt_snapshot.get("bt_status", "stopped"),
            "bt_message": self._bt_snapshot.get("bt_message", ""),
            "bt_mac": bt_mac,
            "bt_name": bt_name,
            "bt_channel": int(self._bt_snapshot.get("bt_channel", 0) or 0),
            "bt_uuid": AIR_MOUSE_BT_UUID,
            "token": self.token,
            "pair_url": pair_url,
            "http_pair_url": http_pair_url,
            "setup_url": setup_url,
            "config": asdict(self.processor.config),
        }
        create_time = air_mouse_config.get_process_create_time(os.getpid())
        if create_time is not None:
            meta["create_time"] = create_time
        return meta

    def _write_runtime_files(self) -> None:
        meta = self.build_runtime_metadata()
        air_mouse_config.atomic_write_json(self.runtime_file, meta, indent=2, restrict_acl=True)
        air_mouse_config.write_pid_file(os.getpid(), pid_file=self.pid_file)

    def _clear_runtime_files(self) -> None:
        air_mouse_config.clear_runtime_file(os.getpid(), runtime_file=self.runtime_file)
        air_mouse_config.clear_pid_file(os.getpid(), pid_file=self.pid_file)

    def _schedule_on_loop(self, fn: Any, *args: Any) -> None:
        """跨线程安全投递回调至 asyncio 事件循环，避免非线程安全访问或事件循环关闭抛错。"""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:
            pass

    async def start(self) -> dict[str, Any]:
        """按传输模式启动蓝牙 RFCOMM 直连与/或加密 Wi-Fi 通道，并持久化运行时元数据。"""
        for label, pval in (
            ("http_port", self.requested_http_port),
            ("https_port", self.requested_https_port),
            ("udp_port", self.requested_udp_port),
        ):
            if not (0 <= pval <= 65535):
                raise ValueError(f"端口 {label}={pval} 越界，须在 0..65535 之间")

        self._loop = asyncio.get_running_loop()

        try:
            if self.enable_bluetooth:
                def _bt_imu(body: bytes) -> None:
                    self._schedule_on_loop(self.handle_bt_imu_body, body)

                def _bt_json(payload: dict[str, Any]) -> dict[str, Any] | None:
                    if str(payload.get("type", "")) == "ping":
                        return {"type": "pong"}
                    self._schedule_on_loop(lambda p=payload: self.dispatch_control_payload(p, client_id="bt"))
                    return None

                def _bt_connected() -> dict[str, Any]:
                    return self._build_initial_config_message()

                def _bt_disconnected() -> None:
                    self._schedule_on_loop(self._release_client_buttons, "bt")

                self._bt_server = BluetoothRfcommServer(
                    auth_token=self.token,
                    require_auth=True,
                    on_imu_body=_bt_imu,
                    on_json_message=_bt_json,
                    on_client_connected=_bt_connected,
                    on_client_disconnected=_bt_disconnected,
                )
                self._bt_snapshot = self._bt_server.start()

            wifi_enabled = self.transport_mode in ("dual", "wifi")
            if wifi_enabled:
                if self.enable_tls:
                    self.cert_bundle = ensure_local_certs(self.cert_dir, self.all_lan_ips)
                    if self.cert_bundle is None and not self.allow_insecure_ws:
                        raise RuntimeError(
                            "TLS 证书初始化失败（缺少 cryptography 库且未开启 allow_insecure_ws），"
                            "拒绝降级启动明文 WebSocket"
                        )
                else:
                    self.cert_bundle = None

                self._app = self._build_app()
                self._runner = web.AppRunner(self._app, access_log=None)
                await self._runner.setup()

                http_site = web.TCPSite(self._runner, self.bind_host, self.requested_http_port)
                await http_site.start()
                if http_site._server and http_site._server.sockets:
                    self.bound_http_port = int(http_site._server.sockets[0].getsockname()[1])

                if self.cert_bundle is not None:
                    ssl_ctx = self.cert_bundle.build_ssl_context()
                    https_site = web.TCPSite(
                        self._runner, self.bind_host, self.requested_https_port, ssl_context=ssl_ctx
                    )
                    await https_site.start()
                    if https_site._server and https_site._server.sockets:
                        self.bound_https_port = int(https_site._server.sockets[0].getsockname()[1])

                loop = asyncio.get_running_loop()
                transport, protocol = await loop.create_datagram_endpoint(
                    lambda: _UdpImuProtocol(self),
                    local_addr=(self.bind_host, self.requested_udp_port),
                )
                self._udp_transport = transport
                self._udp_protocol = protocol if isinstance(protocol, _UdpImuProtocol) else None
                sockname = transport.get_extra_info("sockname")
                if sockname:
                    self.bound_udp_port = int(sockname[1])

            self._write_runtime_files()
            return self.build_runtime_metadata()
        except OSError as exc:
            await self.stop()
            raise OSError(
                f"空中飞鼠端口绑定失败 ({exc})，请检查地址 {self.bind_host} 与端口 "
                f"{self.requested_http_port}/{self.requested_https_port}/{self.requested_udp_port} 是否被占用"
            ) from exc
        except Exception:
            await self.stop()
            raise

    async def stop(self) -> None:
        """优雅关闭蓝牙与网络通道、释放所有按键并清理 PID/元数据文件。"""
        if self._bt_server is not None:
            self._bt_server.stop()
            self._bt_server = None

        for ws in list(self._active_ws):
            try:
                await ws.close()
            except Exception:
                pass
        self._active_ws.clear()
        self._client_buttons.clear()
        self._authed_udp_peers.clear()

        if self._udp_transport is not None:
            self._udp_transport.close()
            self._udp_transport = None
        self._udp_protocol = None

        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        self._app = None

        self.injector.release_all_buttons()
        self.processor.release_all_buttons()

        self.bound_http_port = 0
        self.bound_https_port = 0
        self.bound_udp_port = 0
        self._loop = None
        self._clear_runtime_files()


async def _run_watch_loop(service: AirMouseService) -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    win_stop_thread_stop = threading.Event()
    win_stop_handle = None

    def _request_stop(*_args: Any) -> None:
        if not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except RuntimeError:
                pass

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, ValueError):
                signal.signal(sig, _request_stop)

    if os.name == "nt":
        try:
            k32 = air_mouse_config._win32_kernel32()
            win_stop_handle = k32.CreateEventW(
                None, True, False, air_mouse_config.stop_event_name_for_pid(os.getpid())
            )
            if win_stop_handle:
                def _wait_win_stop() -> None:
                    while not win_stop_thread_stop.is_set():
                        rc = k32.WaitForSingleObject(win_stop_handle, 250)
                        if rc == 0:
                            _request_stop()
                            break

                threading.Thread(target=_wait_win_stop, name="AirMouseStopWait", daemon=True).start()
        except Exception:
            win_stop_handle = None

    meta = await service.start()
    print(
        f"[ConvenientBox AirMouse] 服务已启动: 模式={meta['transport_mode']} | 安全={meta['security_note']} | "
        f"蓝牙={meta['bt_message']} | UDP={meta['udp_port']}",
        flush=True,
    )
    try:
        await stop_event.wait()
    finally:
        win_stop_thread_stop.set()
        if win_stop_handle:
            try:
                air_mouse_config._win32_kernel32().CloseHandle(win_stop_handle)
            except Exception:
                pass
        await service.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ConvenientBox 手机空中飞鼠安全双模服务端")
    parser.add_argument("--watch", action="store_true", help="启动后台空中飞鼠服务并持续监听")
    parser.add_argument("--qr", action="store_true", help="打印当前运行服务的连接信息与终端二维码")
    parser.add_argument("--status", action="store_true", help="以 JSON 格式输出服务运行状态")
    parser.add_argument("--pairing-json", action="store_true", help="以 JSON 格式输出完整配对信息与二维码 Data URI")
    parser.add_argument("--stop", action="store_true", help="停止当前运行中的空中飞鼠后台服务并输出 JSON")
    parser.add_argument("--mode", choices=["dual", "bluetooth", "wifi"], default=None, help="传输模式 (dual/bluetooth/wifi)")
    parser.add_argument("--host", default=None, help="绑定监听地址（默认 auto：移动热点优先或单一物理网卡）")
    parser.add_argument("--http-port", type=int, default=None, help="HTTP 证书引导端口")
    parser.add_argument("--https-port", type=int, default=None, help="HTTPS/WSS 加密控制端口")
    parser.add_argument("--udp-port", type=int, default=None, help="UDP 120Hz IMU 端口")
    parser.add_argument("--no-tls", action="store_true", help="禁用 HTTPS（仅用于调试）")
    parser.add_argument("--allow-insecure-ws", action="store_true", help="允许明文 ws:// 连接（不推荐）")
    parser.add_argument("--replace", action="store_true", help="若已有飞鼠服务正在运行，先优雅终止旧实例再接管端口")
    args = parser.parse_args(argv)

    if args.stop:
        stopped = air_mouse_config.stop_service_by_pid()
        print(json.dumps({"stopped": bool(stopped)}, ensure_ascii=False))
        return 0

    if not args.pairing_json and not args.status and not args.qr:
        active, old_pid = air_mouse_config.read_service_status()
        if active and old_pid is not None and old_pid != os.getpid():
            if args.replace:
                air_mouse_config.stop_service_by_pid()
            else:
                print(
                    f"[提示] 手机空中飞鼠已在运行中 (PID {old_pid})，如需重启接管请传入 --replace",
                    flush=True,
                )
                return 0

    if args.pairing_json:
        meta = air_mouse_config.read_runtime_metadata()
        if not meta:
            print(json.dumps({"running": False}, ensure_ascii=False))
            return 0
        pair_url = str(meta.get("pair_url", "") or "")
        setup_url = str(meta.get("setup_url", "") or "")
        pair_qr = ""
        setup_qr = ""
        qr_error = ""
        try:
            pair_qr = build_qr_data_uri(pair_url) if pair_url else ""
            setup_qr = build_qr_data_uri(setup_url) if setup_url else ""
        except Exception as exc:
            qr_error = str(exc)

        payload: dict[str, Any] = {
            "running": True,
            "pid": int(meta.get("pid", 0) or 0),
            "transport_mode": str(meta.get("transport_mode", "dual")),
            "bind_host": str(meta.get("bind_host", "")),
            "security_note": str(meta.get("security_note", "")),
            "cert_sha256": str(meta.get("cert_sha256", "")),
            "lan_ip": str(meta.get("lan_ip", "")),
            "http_port": int(meta.get("http_port", 0) or 0),
            "https_port": int(meta.get("https_port", 0) or 0),
            "udp_port": int(meta.get("udp_port", 0) or 0),
            "tls_enabled": bool(meta.get("tls_enabled", False)),
            "bt_enabled": bool(meta.get("bt_enabled", False)),
            "bt_available": bool(meta.get("bt_available", False)),
            "bt_status": str(meta.get("bt_status", "")),
            "bt_message": str(meta.get("bt_message", "")),
            "bt_mac": str(meta.get("bt_mac", "")),
            "bt_name": str(meta.get("bt_name", "")),
            "bt_channel": int(meta.get("bt_channel", 0) or 0),
            "pair_url": pair_url,
            "http_pair_url": str(meta.get("http_pair_url", "") or ""),
            "setup_url": setup_url,
            "pair_qr_data_uri": pair_qr,
            "setup_qr_data_uri": setup_qr,
        }
        if qr_error:
            payload["qr_error"] = qr_error
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    if args.status:
        meta = air_mouse_config.read_runtime_metadata()
        print(json.dumps({"running": meta is not None, "runtime": meta}, ensure_ascii=False))
        return 0

    if args.qr:
        meta = air_mouse_config.read_runtime_metadata()
        if not meta:
            print("[提示] 手机空中飞鼠服务尚未启动，请先运行: .\\airmouse.ps1 start", file=sys.stderr)
            return 1
        print(f"传输模式  : {meta.get('transport_mode', 'dual')}")
        print(f"安全绑定  : {meta.get('security_note', meta.get('bind_host', ''))}")
        print(f"蓝牙通道  : {meta.get('bt_message', '未知')} (MAC={meta.get('bt_mac') or '无'})")
        if meta.get("lan_ip"):
            print(f"加密地址  : {meta['pair_url']}")
            print(f"证书指纹  : {meta.get('cert_sha256', '')}")
            if meta.get("setup_url"):
                print(f"iPhone首次: {meta['setup_url']}")
            print(f"UDP 端口  : {meta['udp_port']}")
        if meta.get("pair_url"):
            print("\n--- 手机扫码连接 ---")
            try:
                print(render_qr_ascii(meta["pair_url"]))
            except ImportError as exc:
                print(f"[提示] 未安装 qrcode 依赖，跳过终端二维码打印: {exc}")
        return 0

    am_cfg = air_mouse_config.load_air_mouse_config()
    transport_mode = args.mode if args.mode is not None else str(am_cfg.get("transport_mode", "dual"))
    bind_host = args.host if args.host is not None else str(am_cfg.get("bind_host", "auto"))
    allow_insecure_ws = bool(args.allow_insecure_ws or am_cfg.get("allow_insecure_ws", False))
    http_port = args.http_port if args.http_port is not None else int(am_cfg.get("http_port", 8764))
    https_port = args.https_port if args.https_port is not None else int(am_cfg.get("https_port", 8765))
    udp_port = args.udp_port if args.udp_port is not None else int(am_cfg.get("udp_port", 8766))
    enable_tls = False if args.no_tls else bool(am_cfg.get("enable_tls", True))
    uia_port = int(am_cfg.get("uia_fallback_port", 0))

    service = AirMouseService(
        host=bind_host,
        http_port=http_port,
        https_port=https_port,
        udp_port=udp_port,
        enable_tls=enable_tls,
        transport_mode=transport_mode,
        allow_insecure_ws=allow_insecure_ws,
        config=build_config_from_dict(am_cfg),
        injector=WinInputInjector(uia_fallback_port=uia_port),
    )

    try:
        asyncio.run(_run_watch_loop(service))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        try:
            air_mouse_config.LOGS_DIR.mkdir(parents=True, exist_ok=True)
            err_log = air_mouse_config.LOGS_DIR / "air_mouse_error.log"
            err_log.write_text(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {exc}\n", encoding="utf-8")
        except OSError:
            pass
        print(f"[错误] 空中飞鼠服务启动或运行异常: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
