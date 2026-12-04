"""Windows 原生蓝牙 RFCOMM (SPP) 服务端、SDP 服务注册与流式分帧编解码模块。

零第三方依赖，直接基于 Python 3 标准库 socket(AF_BLUETOOTH, BTPROTO_RFCOMM) 与
Windows BluetoothAPIs.dll / ws2_32.dll 实现：
1. 极简定长/变长二进制帧封装 (<BH + payload)，支持粘包拆包与异常边界防护；
2. 64 位内存对齐严格的 SOCKADDR_BTH (_pack_=1, sizeof==30) 与 WSASetServiceW SDP 注册；
3. 后台 RFCOMM 监听与单活跃会话管理（蓝牙链路层加密 + 断连兜底回调），不依赖任何校园网或 Wi-Fi。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hmac
import json
import os
import socket
import struct
import threading
import time
from typing import Any, Callable
import uuid

from air_mouse_engine import IMU_BODY_STRUCT, unpack_imu_body

# ConvenientBox AirMouse 自定义蓝牙 SPP 服务 UUID（与 Android 端 BtFrameCodec 严格一致）
AIR_MOUSE_BT_UUID = "9a8c2f40-6d3b-4c71-b812-3f6a7c8d9e01"
AIR_MOUSE_BT_SERVICE_NAME = "ConvenientBox AirMouse"

FRAME_IMU = 0x01
FRAME_JSON = 0x02
FRAME_PING = 0x03
FRAME_PONG = 0x04

VALID_BT_FRAME_TYPES = frozenset({FRAME_IMU, FRAME_JSON, FRAME_PING, FRAME_PONG})

# 帧头：<BH -> frame_type(u8, 1B) + payload_len(u16, 2B)
BT_FRAME_HEADER = struct.Struct("<BH")
MAX_BT_FRAME_PAYLOAD = 65535
MAX_DECODER_BUFFER_BYTES = 256 * 1024

AF_BTH = getattr(socket, "AF_BLUETOOTH", 32)
BTHPROTO_RFCOMM = getattr(socket, "BTPROTO_RFCOMM", 3)
NS_BTH = 16
RNRSERVICE_REGISTER = 0
RNRSERVICE_DELETE = 2
SO_BTH_AUTHENTICATE_WIN32 = -0x7FFFFFFF  # 0x80000001 (Win32 signed c_int)
SO_BTH_ENCRYPT_WIN32 = getattr(socket, "SO_BTH_ENCRYPT", 0x2)


# ---------------------------------------------------------------------------
# 1. 跨语言蓝牙分帧协议编解码器
# ---------------------------------------------------------------------------


def encode_bt_frame(frame_type: int, payload: bytes = b"") -> bytes:
    """将载荷封装为 <BH + payload 二进制流帧。"""
    if frame_type not in VALID_BT_FRAME_TYPES:
        raise ValueError(f"非法蓝牙帧类型: {frame_type:#x}")
    if len(payload) > MAX_BT_FRAME_PAYLOAD:
        raise ValueError(f"蓝牙单帧载荷超过 {MAX_BT_FRAME_PAYLOAD} 字节上限: {len(payload)}")
    return BT_FRAME_HEADER.pack(frame_type, len(payload)) + payload


def encode_bt_json(obj: dict[str, Any]) -> bytes:
    """将控制指令字典编码为 FRAME_JSON 蓝牙二进制帧。"""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return encode_bt_frame(FRAME_JSON, raw)


def unpack_bt_imu_body(
    body: bytes,
) -> tuple[int, int, float, float, float, float, float, float, float] | None:
    """解包 31 字节蓝牙 IMU 主体帧（委托公共 unpack_imu_body）。"""
    return unpack_imu_body(body, min_dt=0.0005, max_dt=0.25)


class BluetoothFrameDecoder:
    """蓝牙流式套接字粘包/半包重组解码器，含恶意异常帧与内存膨胀保护。"""

    def __init__(self, max_buffer_bytes: int = MAX_DECODER_BUFFER_BYTES) -> None:
        self._buf = bytearray()
        self._max_buffer_bytes = max(4096, int(max_buffer_bytes))

    def feed(self, chunk: bytes) -> list[tuple[int, bytes]]:
        """喂入新到达字节流并解析出全部完整帧 [(frame_type, payload), ...]。"""
        if not chunk:
            return []
        if len(self._buf) + len(chunk) > self._max_buffer_bytes:
            self._buf.clear()
            raise ValueError("蓝牙接收缓冲区超过安全上限，已重置会话")

        self._buf.extend(chunk)
        frames: list[tuple[int, bytes]] = []
        hdr_size = BT_FRAME_HEADER.size

        while len(self._buf) >= hdr_size:
            frame_type, payload_len = BT_FRAME_HEADER.unpack_from(self._buf, 0)
            if frame_type not in VALID_BT_FRAME_TYPES:
                self._buf.clear()
                raise ValueError(f"收到未知蓝牙帧类型: {frame_type:#x}")
            if frame_type == FRAME_IMU and payload_len != IMU_BODY_STRUCT.size:
                self._buf.clear()
                raise ValueError(f"IMU 蓝牙帧长度无效: {payload_len}")
            if frame_type in (FRAME_PING, FRAME_PONG) and payload_len != 0:
                self._buf.clear()
                raise ValueError(f"心跳帧禁止携带非零载荷: {payload_len}")

            total_len = hdr_size + payload_len
            if len(self._buf) < total_len:
                break

            payload = bytes(self._buf[hdr_size:total_len])
            del self._buf[:total_len]
            frames.append((frame_type, payload))

        return frames


# ---------------------------------------------------------------------------
# 2. Windows 64 位蓝牙原生结构体与 SDP 服务广告器
# ---------------------------------------------------------------------------


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid_str(cls, uuid_str: str) -> "GUID":
        u = uuid.UUID(uuid_str)
        raw = u.bytes_le
        d1, d2, d3 = struct.unpack_from("<IHH", raw, 0)
        d4 = (ctypes.c_ubyte * 8).from_buffer_copy(raw[8:16])
        return cls(d1, d2, d3, d4)


class SOCKADDR_BTH(ctypes.Structure):
    # Windows ws2bth.h 采用 #include <pshpack1.h>，严格 30 字节无对齐填充
    _pack_ = 1
    _fields_ = [
        ("addressFamily", ctypes.c_uint16),
        ("btAddr", ctypes.c_uint64),
        ("serviceClassId", GUID),
        ("port", ctypes.c_uint32),
    ]


class SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [
        ("lpSockaddr", ctypes.c_void_p),
        ("iSockaddrLength", ctypes.c_int),
    ]


class CSADDR_INFO(ctypes.Structure):
    _fields_ = [
        ("LocalAddr", SOCKET_ADDRESS),
        ("RemoteAddr", SOCKET_ADDRESS),
        ("iSocketType", ctypes.c_int),
        ("iProtocol", ctypes.c_int),
    ]


class WSAQUERYSETW(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("lpszServiceInstanceName", wintypes.LPWSTR),
        ("lpServiceClassId", ctypes.POINTER(GUID)),
        ("lpVersion", ctypes.c_void_p),
        ("lpszComment", wintypes.LPWSTR),
        ("dwNameSpace", wintypes.DWORD),
        ("lpNSProviderId", ctypes.c_void_p),
        ("lpszContext", wintypes.LPWSTR),
        ("dwNumberOfProtocols", wintypes.DWORD),
        ("lpafpProtocols", ctypes.c_void_p),
        ("lpszQueryString", wintypes.LPWSTR),
        ("dwNumberOfCsAddrs", wintypes.DWORD),
        ("lpcsaBuffer", ctypes.POINTER(CSADDR_INFO)),
        ("dwOutputFlags", wintypes.DWORD),
        ("lpBlob", ctypes.c_void_p),
    ]


class BLUETOOTH_FIND_RADIO_PARAMS(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD)]


class BLUETOOTH_RADIO_INFO(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("address", ctypes.c_uint64),
        ("szName", wintypes.WCHAR * 248),
        ("ulClassofDevice", wintypes.ULONG),
        ("lmpSubversion", wintypes.USHORT),
        ("manufacturer", wintypes.USHORT),
    ]


def format_bt_mac(addr_u64: int) -> str:
    """将 Windows 小端 BTH_ADDR(uint64) 格式化为标准 AA:BB:CC:DD:EE:FF 字符串。"""
    raw = int(addr_u64).to_bytes(8, "little")[:6][::-1]
    return ":".join(f"{b:02X}" for b in raw)


def parse_bt_mac_u64(mac_str: str) -> int:
    """将 MAC 字符串转换为 Windows BTH_ADDR(uint64)；无效或全零返回 0。"""
    cleaned = mac_str.replace(":", "").replace("-", "").strip()
    if len(cleaned) != 12:
        return 0
    try:
        return int(cleaned, 16)
    except ValueError:
        return 0


def get_local_bluetooth_radio_info() -> dict[str, str] | None:
    """
    读取 Windows 本机首个可用蓝牙适配器信息。

    返回 {"name": ..., "mac": ...}；非 Windows、无蓝牙适配器或系统蓝牙开关关闭时返回 None。
    """
    if os.name != "nt":
        return None
    try:
        bth = ctypes.WinDLL("BluetoothAPIs.dll", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    except OSError:
        return None

    bth.BluetoothFindFirstRadio.argtypes = [
        ctypes.POINTER(BLUETOOTH_FIND_RADIO_PARAMS),
        ctypes.POINTER(wintypes.HANDLE),
    ]
    bth.BluetoothFindFirstRadio.restype = wintypes.HANDLE
    bth.BluetoothFindNextRadio.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    bth.BluetoothFindNextRadio.restype = wintypes.BOOL
    bth.BluetoothGetRadioInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(BLUETOOTH_RADIO_INFO),
    ]
    bth.BluetoothGetRadioInfo.restype = wintypes.DWORD
    bth.BluetoothFindRadioClose.argtypes = [wintypes.HANDLE]
    bth.BluetoothFindRadioClose.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    params = BLUETOOTH_FIND_RADIO_PARAMS(ctypes.sizeof(BLUETOOTH_FIND_RADIO_PARAMS))
    h_radio = wintypes.HANDLE()
    h_find = bth.BluetoothFindFirstRadio(ctypes.byref(params), ctypes.byref(h_radio))
    if not h_find:
        return None

    try:
        while True:
            try:
                info = BLUETOOTH_RADIO_INFO()
                info.dwSize = ctypes.sizeof(BLUETOOTH_RADIO_INFO)
                if h_radio.value and bth.BluetoothGetRadioInfo(h_radio, ctypes.byref(info)) == 0:
                    mac = format_bt_mac(info.address)
                    name = str(info.szName or "").strip() or socket.gethostname()
                    return {"name": name, "mac": mac}
            finally:
                if h_radio.value:
                    k32.CloseHandle(h_radio)
                    h_radio = wintypes.HANDLE()

            if not bth.BluetoothFindNextRadio(h_find, ctypes.byref(h_radio)):
                return None
    finally:
        if h_radio.value:
            k32.CloseHandle(h_radio)
        bth.BluetoothFindRadioClose(h_find)


class WindowsBluetoothSdpAdvertiser:
    """将本地监听的 RFCOMM 通道通过 WSASetServiceW 注册到 Windows 蓝牙 SDP 记录。"""

    def __init__(
        self,
        *,
        channel: int,
        local_mac: str = "",
        service_uuid: str = AIR_MOUSE_BT_UUID,
        service_name: str = AIR_MOUSE_BT_SERVICE_NAME,
    ) -> None:
        self.channel = int(channel)
        self.local_mac = local_mac
        self.service_uuid = service_uuid
        self.service_name = service_name
        self._registered = False
        # 保留所有 ctypes 对象引用直至 unregister()，避免指针悬空
        self._refs: tuple[Any, ...] | None = None
        self._ws2_32 = None

    def register(self) -> tuple[bool, str]:
        """向本地 SDP 注册 SPP UUID 记录；返回 (是否成功, 说明信息)。"""
        if os.name != "nt":
            return False, "非 Windows 平台跳过 WSASetServiceW SDP 注册"
        if ctypes.sizeof(SOCKADDR_BTH) != 30:
            return False, f"SOCKADDR_BTH 结构体大小异常: {ctypes.sizeof(SOCKADDR_BTH)}"
        try:
            ws2 = ctypes.WinDLL("ws2_32.dll", use_last_error=True)
        except OSError as exc:
            return False, f"加载 ws2_32.dll 失败: {exc}"

        ws2.WSASetServiceW.argtypes = [
            ctypes.POINTER(WSAQUERYSETW),
            ctypes.c_int,
            wintypes.DWORD,
        ]
        ws2.WSASetServiceW.restype = ctypes.c_int
        ws2.WSAGetLastError.argtypes = []
        ws2.WSAGetLastError.restype = ctypes.c_int

        guid = GUID.from_uuid_str(self.service_uuid)
        sockaddr = SOCKADDR_BTH()
        sockaddr.addressFamily = AF_BTH
        sockaddr.btAddr = parse_bt_mac_u64(self.local_mac)
        sockaddr.serviceClassId = guid
        sockaddr.port = self.channel

        csaddr = CSADDR_INFO()
        csaddr.LocalAddr.lpSockaddr = ctypes.addressof(sockaddr)
        csaddr.LocalAddr.iSockaddrLength = ctypes.sizeof(SOCKADDR_BTH)
        csaddr.RemoteAddr.lpSockaddr = None
        csaddr.RemoteAddr.iSockaddrLength = 0
        csaddr.iSocketType = socket.SOCK_STREAM
        csaddr.iProtocol = BTHPROTO_RFCOMM

        svc_name_buf = ctypes.create_unicode_buffer(self.service_name)
        comment_buf = ctypes.create_unicode_buffer("ConvenientBox AirMouse Encrypted RFCOMM")

        queryset = WSAQUERYSETW()
        queryset.dwSize = ctypes.sizeof(WSAQUERYSETW)
        queryset.lpszServiceInstanceName = ctypes.cast(svc_name_buf, wintypes.LPWSTR)
        queryset.lpServiceClassId = ctypes.pointer(guid)
        queryset.lpszComment = ctypes.cast(comment_buf, wintypes.LPWSTR)
        queryset.dwNameSpace = NS_BTH
        queryset.dwNumberOfCsAddrs = 1
        queryset.lpcsaBuffer = ctypes.pointer(csaddr)

        rc = ws2.WSASetServiceW(ctypes.byref(queryset), RNRSERVICE_REGISTER, 0)
        if rc != 0:
            err = ws2.WSAGetLastError()
            return False, f"WSASetServiceW 注册失败 (WSAError={err})"

        self._ws2_32 = ws2
        self._refs = (guid, sockaddr, csaddr, svc_name_buf, comment_buf, queryset)
        self._registered = True
        return True, f"SDP 服务已注册 (channel={self.channel})"

    def unregister(self) -> None:
        """注销已发布的 SDP 记录。"""
        if not self._registered or self._ws2_32 is None or self._refs is None:
            return
        try:
            queryset = self._refs[-1]
            self._ws2_32.WSASetServiceW(ctypes.byref(queryset), RNRSERVICE_DELETE, 0)
        except Exception:
            pass
        finally:
            self._registered = False
            self._refs = None


# ---------------------------------------------------------------------------
# 3. 后台蓝牙 RFCOMM 服务端
# ---------------------------------------------------------------------------


class BluetoothRfcommServer:
    """
    独立后台线程运行的蓝牙 RFCOMM 服务端，支持：
    - 无局域网零端口隔离直连；
    - 系统级蓝牙链路配对加密 (SO_BTH_ENCRYPT)；
    - 与 WebSocket 同构的 IMU 二进制流 + JSON 控制指令回调。
    """

    def __init__(
        self,
        *,
        service_uuid: str = AIR_MOUSE_BT_UUID,
        auth_token: str = "",
        require_auth: bool = False,
        auth_timeout_s: float = 3.0,
        idle_timeout_s: float = 25.0,
        on_imu_body: Callable[[bytes], None],
        on_json_message: Callable[[dict[str, Any]], dict[str, Any] | None],
        on_client_connected: Callable[[], dict[str, Any] | None],
        on_client_disconnected: Callable[[], None],
    ) -> None:
        self.service_uuid = service_uuid
        self._auth_token = str(auth_token or "").strip()
        self._require_auth = bool(require_auth and self._auth_token)
        self._auth_timeout_s = max(0.5, float(auth_timeout_s))
        self._idle_timeout_s = max(2.0, float(idle_timeout_s))
        self._on_imu_body = on_imu_body
        self._on_json_message = on_json_message
        self._on_client_connected = on_client_connected
        self._on_client_disconnected = on_client_disconnected

        self.status: str = "stopped"
        self.status_message: str = "尚未启动"
        self.local_mac: str = ""
        self.local_name: str = ""
        self.channel: int = 0
        self.sdp_registered: bool = False
        self.link_encrypted: bool = False
        self.link_authenticated: bool = False

        self._stop_event = threading.Event()
        self._server_sock: socket.socket | None = None
        self._client_sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._accept_thread: threading.Thread | None = None
        self._advertiser: WindowsBluetoothSdpAdvertiser | None = None

    @property
    def is_listening(self) -> bool:
        return self.status == "listening" and self._server_sock is not None

    @property
    def has_active_client(self) -> bool:
        return self._client_sock is not None

    def start(self) -> dict[str, Any]:
        """启动蓝牙 RFCOMM 监听；无硬件或蓝牙开关关闭时优雅降级返回状态而不崩溃。"""
        if not hasattr(socket, "AF_BLUETOOTH") or not hasattr(socket, "BTPROTO_RFCOMM"):
            self.status = "unsupported"
            self.status_message = "当前 Python 运行时不支持 AF_BLUETOOTH"
            return self.snapshot()

        if os.name == "nt":
            radio = get_local_bluetooth_radio_info()
            if radio is None:
                self.status = "adapter_off"
                self.status_message = "未检测到已开启的本机蓝牙（请在 Windows 设置打开蓝牙）"
                return self.snapshot()
            self.local_mac = radio["mac"]
            self.local_name = radio["name"]
        else:
            self.local_mac = getattr(socket, "BDADDR_ANY", "00:00:00:00:00:00")
            self.local_name = socket.gethostname()

        sock: socket.socket | None = None
        try:
            sock = socket.socket(AF_BTH, socket.SOCK_STREAM, BTHPROTO_RFCOMM)
            sol_rfcomm = getattr(socket, "SOL_RFCOMM", BTHPROTO_RFCOMM)
            self.link_authenticated = self._try_set_bt_sockopt(sock, sol_rfcomm, SO_BTH_AUTHENTICATE_WIN32)
            self.link_encrypted = self._try_set_bt_sockopt(sock, sol_rfcomm, SO_BTH_ENCRYPT_WIN32)

            bind_host = self.local_mac or getattr(socket, "BDADDR_ANY", "00:00:00:00:00:00")
            bound = False
            last_exc: Exception | None = None
            for port_cand in (0, -1, 4, 5, 6, 7, 8):
                try:
                    sock.bind((bind_host, port_cand))
                    bound = True
                    break
                except OSError as exc:
                    last_exc = exc
            if not bound:
                raise last_exc or OSError("蓝牙 RFCOMM 端口绑定失败")

            sock.listen(1)
            sock.settimeout(0.5)
            sockname = sock.getsockname()
            self.channel = int(sockname[1]) if isinstance(sockname, tuple) and len(sockname) >= 2 else 0
            if isinstance(sockname, tuple) and sockname and sockname[0] and sockname[0] != "00:00:00:00:00:00":
                self.local_mac = str(sockname[0]).upper()

            self._advertiser = WindowsBluetoothSdpAdvertiser(
                channel=self.channel,
                local_mac=self.local_mac,
                service_uuid=self.service_uuid,
            )
            sdp_ok, sdp_msg = self._advertiser.register()
            self.sdp_registered = sdp_ok
            if not sdp_ok and os.name == "nt":
                # SDP 未成功仍可能无法被 UUID 发现，记录原因并中止暴露半初始化状态
                self.status = "error"
                self.status_message = sdp_msg
                sock.close()
                return self.snapshot()

            self._server_sock = sock
            self._stop_event.clear()
            self._accept_thread = threading.Thread(
                target=self._accept_loop,
                name="AirMouseBtAccept",
                daemon=True,
            )
            self._accept_thread.start()
            self.status = "listening"
            self.status_message = f"蓝牙已就绪（{self.local_name} · 通道 {self.channel}）"
        except OSError as exc:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            self._server_sock = None
            self.status = "adapter_off" if getattr(exc, "winerror", None) == 10050 else "error"
            self.status_message = f"蓝牙监听启动失败: {exc}"
        return self.snapshot()

    def stop(self) -> None:
        """停止蓝牙监听、强制断开活跃客户端并注销 SDP 记录。"""
        self._stop_event.set()
        self._close_client_socket()
        srv = self._server_sock
        self._server_sock = None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        if self._advertiser is not None:
            self._advertiser.unregister()
            self._advertiser = None
        if self._accept_thread is not None and self._accept_thread.is_alive():
            self._accept_thread.join(timeout=1.5)
        self._accept_thread = None
        self.status = "stopped"

    @staticmethod
    def _try_set_bt_sockopt(sock: socket.socket, sol_rfcomm: int, option: int | None) -> bool:
        if option is None:
            return False
        for level in (sol_rfcomm, socket.SOL_SOCKET):
            try:
                sock.setsockopt(level, option, 1)
                return True
            except OSError:
                continue
        return False

    def send_json(self, obj: dict[str, Any]) -> bool:
        """线程安全地向当前已连接的蓝牙手机客户端推送 JSON 帧。"""
        try:
            raw = encode_bt_json(obj)
        except ValueError:
            return False
        return self._send_raw(raw)

    def _send_raw(self, raw: bytes) -> bool:
        with self._send_lock:
            cli = self._client_sock
            if cli is None:
                return False
            try:
                cli.sendall(raw)
                return True
            except OSError:
                return False

    def _close_client_socket(self) -> None:
        with self._send_lock:
            cli = self._client_sock
            self._client_sock = None
        if cli is not None:
            try:
                cli.close()
            except OSError:
                pass

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            srv = self._server_sock
            if srv is None:
                break
            try:
                client_sock, _peer = srv.accept()
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                break

            client_sock.settimeout(1.0)
            self._handle_client_session(client_sock)

    def _handle_client_session(self, client_sock: socket.socket) -> None:
        # 切换为新连接前关闭潜在残留连接
        self._close_client_socket()
        with self._send_lock:
            self._client_sock = client_sock
        decoder = BluetoothFrameDecoder()
        authed = not self._require_auth
        connected_at = time.monotonic()
        last_rx = connected_at
        config_pushed = False

        try:
            if authed:
                init_cfg = self._on_client_connected()
                config_pushed = True
                if init_cfg is not None:
                    self.send_json(init_cfg)

            while not self._stop_event.is_set():
                try:
                    data = client_sock.recv(4096)
                except (TimeoutError, socket.timeout):
                    now = time.monotonic()
                    if not authed and (now - connected_at) > self._auth_timeout_s:
                        break
                    if (now - last_rx) > self._idle_timeout_s:
                        break
                    continue
                except OSError:
                    break
                if not data:
                    break
                last_rx = time.monotonic()

                try:
                    frames = decoder.feed(data)
                except ValueError:
                    break

                should_close = False
                for frame_type, payload in frames:
                    if frame_type == FRAME_PING:
                        self._send_raw(encode_bt_frame(FRAME_PONG))
                        continue
                    if frame_type == FRAME_PONG:
                        continue

                    if frame_type == FRAME_JSON:
                        try:
                            obj = json.loads(payload.decode("utf-8"))
                        except Exception:
                            continue
                        if not isinstance(obj, dict):
                            continue

                        msg_type = str(obj.get("type", "")).strip()
                        if not authed:
                            if msg_type == "auth":
                                tok = str(obj.get("token", "") or "").strip()
                                if tok and hmac.compare_digest(tok, self._auth_token):
                                    authed = True
                                    init_cfg = self._on_client_connected()
                                    config_pushed = True
                                    if init_cfg is not None:
                                        self.send_json(init_cfg)
                                else:
                                    self.send_json(
                                        {
                                            "type": "auth_error",
                                            "reason": "蓝牙配对令牌校验失败，请重新扫码配对",
                                        }
                                    )
                                    should_close = True
                                    break
                            continue

                        try:
                            reply = self._on_json_message(obj)
                            if reply is not None:
                                self.send_json(reply)
                        except Exception:
                            pass
                        continue

                    if frame_type == FRAME_IMU:
                        if not authed:
                            continue
                        try:
                            self._on_imu_body(payload)
                        except Exception:
                            pass

                if should_close:
                    break
        finally:
            self._close_client_socket()
            if config_pushed:
                try:
                    self._on_client_disconnected()
                except Exception:
                    pass

    def snapshot(self) -> dict[str, Any]:
        return {
            "bt_available": self.is_listening,
            "bt_status": self.status,
            "bt_message": self.status_message,
            "bt_mac": self.local_mac,
            "bt_name": self.local_name,
            "bt_channel": self.channel,
            "bt_uuid": self.service_uuid,
            "bt_sdp": self.sdp_registered,
            "bt_encrypted": self.link_encrypted,
            "bt_authenticated": self.link_authenticated,
        }
