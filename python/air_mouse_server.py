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
import os
from pathlib import Path
import secrets
import signal
import sys
import time
from typing import Any

from aiohttp import WSMsgType, web

# 确保从任意工作目录启动都能导入同级模块
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from air_mouse_engine import (  # noqa: E402
    FLAG_CLUTCH_ACTIVE,
    FLAG_FREE_MODE,
    FLAG_IOS_COORD,
    VALID_MOUSE_BUTTONS,
    AirMouseConfig,
    AirMouseProcessor,
    unpack_and_verify_imu_packet,
)
from air_mouse_tls import CertBundle, detect_lan_ips, ensure_local_certs  # noqa: E402
from common_config import load_config  # noqa: E402
import toolbox_core  # noqa: E402
from win_input import WinInputInjector  # noqa: E402


WEB_ROOT = _THIS_DIR / "air_mouse_web"
DEFAULT_CERT_DIR = toolbox_core.LOGS_DIR / "air_mouse_certs"
RUNTIME_META_FILE = toolbox_core.LOGS_DIR / "air_mouse_runtime.json"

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


def build_config_from_dict(raw_cfg: dict[str, Any]) -> AirMouseConfig:
    """从 ConvenientBox 全局配置中提取经过有限性与范围钳位后的 AirMouseConfig 实例。"""
    am = raw_cfg.get("air_mouse", {}) if isinstance(raw_cfg, dict) else {}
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
            except (ValueError, TypeError):
                pass
    for bool_name in ("invert_x", "invert_y", "free_mode"):
        if bool_name in am:
            updates[bool_name] = bool(am[bool_name])
    if updates:
        proc.update_config(**updates)
    return proc.config


class _UdpImuProtocol(asyncio.DatagramProtocol):
    """处理 120Hz UDP 二进制 IMU 帧的异步数据报协议。"""

    def __init__(self, service: "AirMouseService") -> None:
        self._service = service
        self._last_seq_by_peer: dict[str, tuple[int, float]] = {}

    def reset_peer(self, peer_ip: str | None) -> None:
        """新会话建立时重置该客户端的 UDP 序号状态，避免 2 秒内快速重连被拒。"""
        if peer_ip:
            self._last_seq_by_peer.pop(peer_ip, None)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        peer_ip = addr[0]
        now = time.monotonic()
        prev_seq, prev_ts = self._last_seq_by_peer.get(peer_ip, (-1, 0.0))
        # 若同源客户端重启（超时 >2s 且序号归零重启），允许从新序号开始
        effective_last = -1 if (now - prev_ts > 2.0 and prev_seq > 0) else prev_seq
        parsed = unpack_and_verify_imu_packet(
            data, self._service.session_key, effective_last
        )
        if parsed is None:
            return
        seq, flags, gx, gy, gz, grav_x, grav_y, grav_z, dt = parsed
        self._last_seq_by_peer[peer_ip] = (seq, now)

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


class AirMouseService:
    """集 HTTP 引导、HTTPS/WSS 控制、UDP 传感器流于一体的 PC 空中飞鼠服务。"""

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        http_port: int = 8764,
        https_port: int = 8765,
        udp_port: int = 8766,
        enable_tls: bool = True,
        cert_dir: Path | None = None,
        runtime_file: Path | None = None,
        pid_file: Path | None = None,
        token: str | None = None,
        config: AirMouseConfig | None = None,
        injector: WinInputInjector | None = None,
        lan_ips: tuple[str, list[str]] | None = None,
    ) -> None:
        self.host = host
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
            self.primary_ip, self.all_lan_ips = lan_ips
        else:
            self.primary_ip, self.all_lan_ips = detect_lan_ips()

        self.cert_bundle: CertBundle | None = None
        self.bound_http_port = 0
        self.bound_https_port = 0
        self.bound_udp_port = 0

        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None
        self._udp_transport: asyncio.DatagramTransport | None = None
        self._udp_protocol: _UdpImuProtocol | None = None
        self._active_ws: set[web.WebSocketResponse] = set()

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
                "tls_enabled": self.cert_bundle is not None,
                "http_port": self.bound_http_port,
                "https_port": self.bound_https_port,
                "udp_port": self.bound_udp_port,
            }
        )

    async def _handle_ws(self, request: web.Request) -> web.StreamResponse:
        client_token = request.query.get("token", "")
        if not client_token or not hmac.compare_digest(client_token, self.token):
            return web.Response(status=403, text="Forbidden: invalid token")
        if len(self._active_ws) >= MAX_WS_CLIENTS:
            return web.Response(status=429, text="Too Many Clients")

        ws = web.WebSocketResponse(heartbeat=20.0, max_msg_size=MAX_WS_MSG_BYTES)
        await ws.prepare(request)
        self._active_ws.add(ws)
        if self._udp_protocol is not None:
            peername = request.transport.get_extra_info("peername") if request.transport else None
            peer_ip = str(peername[0]) if peername else (request.remote or "")
            self._udp_protocol.reset_peer(peer_ip)

        try:
            await ws.send_json(
                {
                    "type": "config",
                    "data": {
                        "sensitivity": self.processor.config.sensitivity,
                        "touch_sensitivity": self.processor.config.touch_sensitivity,
                        "free_mode": self.processor.config.free_mode,
                        "invert_x": self.processor.config.invert_x,
                        "invert_y": self.processor.config.invert_y,
                    },
                }
            )
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        await self._dispatch_ws_message(ws, msg.data)
                    except Exception:
                        # 保护性捕获（如焦点处于安全桌面时 Win32 调用偶发失败），不中断会话
                        pass
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self._active_ws.discard(ws)
            if not self._active_ws:
                self.injector.release_all_buttons()
                self.processor.release_all_buttons()
        return ws

    async def _dispatch_ws_message(self, ws: web.WebSocketResponse, raw_text: str) -> None:
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError:
            return
        if not isinstance(payload, dict):
            return

        msg_type = str(payload.get("type", ""))
        now = time.monotonic()

        if msg_type == "imu":
            try:
                dx, dy = self.processor.process_imu(
                    float(payload.get("gx", 0.0)),
                    float(payload.get("gy", 0.0)),
                    float(payload.get("gz", 0.0)),
                    float(payload.get("grav_x", 0.0)),
                    float(payload.get("grav_y", 0.0)),
                    float(payload.get("grav_z", -9.8)),
                    float(payload.get("dt", 0.016)),
                    clutch_active=bool(payload.get("clutch", True)),
                    is_ios_coord=bool(payload.get("ios", False)),
                    now=now,
                )
            except (ValueError, TypeError):
                return
            if dx or dy:
                self.injector.move_relative(dx, dy)
            return

        if msg_type == "touch_move":
            try:
                raw_dx = max(-800.0, min(800.0, float(payload.get("dx", 0.0))))
                raw_dy = max(-800.0, min(800.0, float(payload.get("dy", 0.0))))
                dx, dy = self.processor.process_touchpad(raw_dx, raw_dy, now=now)
            except (ValueError, TypeError):
                return
            if dx or dy:
                self.injector.move_relative(dx, dy)
            return

        if msg_type == "mouse_button":
            button = str(payload.get("button", "left")).strip().lower()
            action = str(payload.get("action", "click")).strip().lower()
            if button not in VALID_MOUSE_BUTTONS or action not in (
                "down",
                "up",
                "click",
                "double_click",
            ):
                return
            try:
                if action == "down":
                    back_dx, back_dy = self.processor.on_button_down(button, now=now)
                    if back_dx or back_dy:
                        self.injector.move_relative(back_dx, back_dy)
                    self.injector.mouse_button(button, "down")
                elif action == "up":
                    self.injector.mouse_button(button, "up")
                    self.processor.on_button_up(button, now=now)
                elif action in ("click", "double_click"):
                    back_dx, back_dy = self.processor.on_button_down(button, now=now)
                    if back_dx or back_dy:
                        self.injector.move_relative(back_dx, back_dy)
                    self.injector.mouse_button(button, action)
                    self.processor.on_button_up(button, now=now)
            except ValueError:
                return
            return

        if msg_type == "wheel":
            try:
                dy = max(-2400, min(2400, int(payload.get("dy", 0))))
                dx = max(-2400, min(2400, int(payload.get("dx", 0))))
            except (ValueError, TypeError):
                return
            if dy or dx:
                self.injector.mouse_wheel(dy, dx)
            return

        if msg_type == "text":
            text = str(payload.get("text", ""))
            if text:
                self.injector.send_text(text[:MAX_TEXT_LEN])
            return

        if msg_type == "key_combo":
            name = str(payload.get("name", ""))
            if name:
                try:
                    self.injector.send_key_combo(name)
                except ValueError:
                    pass
            return

        if msg_type == "recenter":
            self.processor.reset_motion_state()
            self.injector.move_center()
            return

        if msg_type == "config":
            data = payload.get("data", {})
            if isinstance(data, dict):
                allowed: dict[str, float | bool] = {}
                for k in ("sensitivity", "touch_sensitivity"):
                    if k in data:
                        try:
                            allowed[k] = float(data[k])
                        except (ValueError, TypeError):
                            pass
                for k in ("invert_x", "invert_y", "free_mode"):
                    if k in data:
                        allowed[k] = bool(data[k])
                if allowed:
                    self.processor.update_config(**allowed)
            return

        if msg_type == "ping":
            await ws.send_json({"type": "pong"})

    def build_runtime_metadata(self) -> dict[str, Any]:
        """构建运行时连接信息快照（供 QR 面板、CLI 与原生客户端读取）。"""
        tls_ok = self.cert_bundle is not None and self.bound_https_port > 0
        primary_scheme = "https" if tls_ok else "http"
        primary_port = self.bound_https_port if tls_ok else self.bound_http_port
        pair_url = (
            f"{primary_scheme}://{self.primary_ip}:{primary_port}/"
            f"?token={self.token}&hp={self.bound_http_port}&up={self.bound_udp_port}"
        )
        http_pair_url = (
            f"http://{self.primary_ip}:{self.bound_http_port}/"
            f"?token={self.token}&hp={self.bound_http_port}&up={self.bound_udp_port}"
        )
        setup_url = f"http://{self.primary_ip}:{self.bound_http_port}/setup?token={self.token}"
        android_payload = json.dumps(
            {
                "v": 1,
                "ip": self.primary_ip,
                "ips": self.all_lan_ips,
                "http_port": self.bound_http_port,
                "https_port": self.bound_https_port,
                "udp_port": self.bound_udp_port,
                "tls": tls_ok,
                "token": self.token,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return {
            "pid": os.getpid(),
            "lan_ip": self.primary_ip,
            "all_lan_ips": self.all_lan_ips,
            "http_port": self.bound_http_port,
            "https_port": self.bound_https_port,
            "udp_port": self.bound_udp_port,
            "tls_enabled": tls_ok,
            "token": self.token,
            "pair_url": pair_url,
            "http_pair_url": http_pair_url,
            "setup_url": setup_url,
            "android_payload": android_payload,
            "config": asdict(self.processor.config),
        }

    def _write_runtime_files(self) -> None:
        meta = self.build_runtime_metadata()
        self.runtime_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.runtime_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.runtime_file)
        if self.pid_file is not None or "air_mouse" in toolbox_core.WATCHER_PID_FILES:
            toolbox_core.write_watcher_pid("air_mouse", os.getpid(), pid_file=self.pid_file)

    def _clear_runtime_files(self) -> None:
        try:
            self.runtime_file.unlink(missing_ok=True)
        except OSError:
            pass
        if self.pid_file is not None or "air_mouse" in toolbox_core.WATCHER_PID_FILES:
            toolbox_core.clear_watcher_pid("air_mouse", os.getpid(), pid_file=self.pid_file)

    async def start(self) -> dict[str, Any]:
        """启动 HTTP、HTTPS 与 UDP 监听并持久化运行时连接元数据。"""
        if self.enable_tls:
            self.cert_bundle = ensure_local_certs(self.cert_dir, self.all_lan_ips)
        else:
            self.cert_bundle = None

        self._app = self._build_app()
        self._runner = web.AppRunner(self._app, access_log=None)
        await self._runner.setup()

        try:
            http_site = web.TCPSite(self._runner, self.host, self.requested_http_port)
            await http_site.start()
            if http_site._server and http_site._server.sockets:
                self.bound_http_port = int(http_site._server.sockets[0].getsockname()[1])

            if self.cert_bundle is not None:
                ssl_ctx = self.cert_bundle.build_ssl_context()
                https_site = web.TCPSite(
                    self._runner, self.host, self.requested_https_port, ssl_context=ssl_ctx
                )
                await https_site.start()
                if https_site._server and https_site._server.sockets:
                    self.bound_https_port = int(https_site._server.sockets[0].getsockname()[1])

            loop = asyncio.get_running_loop()
            transport, protocol = await loop.create_datagram_endpoint(
                lambda: _UdpImuProtocol(self),
                local_addr=(self.host, self.requested_udp_port),
            )
            self._udp_transport = transport
            self._udp_protocol = protocol if isinstance(protocol, _UdpImuProtocol) else None
            sockname = transport.get_extra_info("sockname")
            if sockname:
                self.bound_udp_port = int(sockname[1])
        except OSError as exc:
            await self.stop()
            raise OSError(
                f"空中飞鼠端口绑定失败 ({exc})，请检查端口 "
                f"{self.requested_http_port}/{self.requested_https_port}/{self.requested_udp_port} 是否被占用"
            ) from exc

        self._write_runtime_files()
        return self.build_runtime_metadata()

    async def stop(self) -> None:
        """优雅关闭连接、释放所有按键并清理 PID/元数据文件。"""
        self.injector.release_all_buttons()
        for ws in list(self._active_ws):
            try:
                await ws.close()
            except Exception:
                pass
        self._active_ws.clear()

        if self._udp_transport is not None:
            self._udp_transport.close()
            self._udp_transport = None

        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

        self._clear_runtime_files()


async def _run_watch_loop(service: AirMouseService) -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop(*_args: Any) -> None:
        loop.call_soon_threadsafe(stop_event.set)

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, ValueError):
                signal.signal(sig, _request_stop)

    meta = await service.start()
    print(
        f"[ConvenientBox AirMouse] 服务已启动: 直连={meta['pair_url']} | 证书引导={meta['setup_url']} | UDP={meta['udp_port']}",
        flush=True,
    )
    try:
        await stop_event.wait()
    finally:
        await service.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ConvenientBox 手机空中飞鼠服务端")
    parser.add_argument("--watch", action="store_true", help="启动后台空中飞鼠服务并持续监听")
    parser.add_argument("--qr", action="store_true", help="打印当前运行服务的扫码链接与终端二维码")
    parser.add_argument("--status", action="store_true", help="以 JSON 格式输出服务运行状态")
    parser.add_argument("--host", default="0.0.0.0", help="绑定监听地址（默认 0.0.0.0）")
    parser.add_argument("--http-port", type=int, default=None, help="HTTP 引导/兜底端口")
    parser.add_argument("--https-port", type=int, default=None, help="HTTPS 满血端口")
    parser.add_argument("--udp-port", type=int, default=None, help="UDP 120Hz IMU 端口")
    parser.add_argument("--no-tls", action="store_true", help="禁用 HTTPS（仅用于调试）")
    args = parser.parse_args(argv)

    if args.status:
        meta = toolbox_core.read_air_mouse_runtime()
        print(json.dumps({"running": meta is not None, "runtime": meta}, ensure_ascii=False))
        return 0

    if args.qr:
        meta = toolbox_core.read_air_mouse_runtime()
        if not meta:
            print("[提示] 手机空中飞鼠服务尚未启动，请先运行: cbox air-mouse start", file=sys.stderr)
            return 1
        print(f"局域网 IP : {meta['lan_ip']}")
        print(f"直连地址  : {meta['pair_url']}")
        print(f"iPhone首次: {meta['setup_url']}")
        print(f"UDP 端口  : {meta['udp_port']}")
        print("\n--- 手机扫码直连 ---")
        print(render_qr_ascii(meta["pair_url"]))
        return 0

    cfg_dict = load_config()
    am_cfg = cfg_dict.get("air_mouse", {}) if isinstance(cfg_dict, dict) else {}
    http_port = args.http_port if args.http_port is not None else int(am_cfg.get("http_port", 8764))
    https_port = args.https_port if args.https_port is not None else int(am_cfg.get("https_port", 8765))
    udp_port = args.udp_port if args.udp_port is not None else int(am_cfg.get("udp_port", 8766))
    enable_tls = False if args.no_tls else bool(am_cfg.get("enable_tls", True))
    uia_port = int(am_cfg.get("uia_fallback_port", 0))

    service = AirMouseService(
        host=args.host,
        http_port=http_port,
        https_port=https_port,
        udp_port=udp_port,
        enable_tls=enable_tls,
        config=build_config_from_dict(cfg_dict),
        injector=WinInputInjector(uia_fallback_port=uia_port),
    )

    try:
        asyncio.run(_run_watch_loop(service))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
