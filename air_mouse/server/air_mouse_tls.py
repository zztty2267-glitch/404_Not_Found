"""局域网 IP 探测与本地 Root CA + 动态 SAN 叶证书自动签发模块。

专用于解锁 iOS Safari 在局域网下的 HTTPS Secure Context（DeviceMotion 陀螺仪权限），
首次安装信任 Root CA 后，即便 PC 更换局域网 IP 也会由同一 Root CA 自动无感重签叶证书。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
from typing import Iterable


@dataclass
class CertBundle:
    """本地 TLS 证书路径及公钥/叶证书指纹集合。"""

    ca_cert_pem: Path
    ca_cert_der: Path
    server_cert_pem: Path
    server_key_pem: Path
    san_ips: list[str]
    server_cert_sha256: str = ""

    def build_ssl_context(self) -> ssl.SSLContext:
        """构建服务端 SSLContext。"""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(
            certfile=str(self.server_cert_pem),
            keyfile=str(self.server_key_pem),
        )
        return ctx


def compute_pem_cert_sha256(pem_path: Path) -> str:
    """计算 PEM 证书 DER 编码的 SHA-256 指纹（64 位小写十六进制）。"""
    try:
        pem_text = Path(pem_path).read_text(encoding="utf-8")
        der_bytes = ssl.PEM_cert_to_DER_cert(pem_text)
        return hashlib.sha256(der_bytes).hexdigest().lower()
    except Exception:
        return ""


def _is_valid_lan_ipv4(ip_str: str) -> bool:
    """筛选适合局域网手机连接的私有 IPv4（排除回环、APIPA 与常见代理网段）。"""
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ipaddress.AddressValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    # 排除 Clash/Mihomo 等常见 Tun 虚拟网卡保留段 198.18.0.0/15
    if addr in ipaddress.IPv4Network("198.18.0.0/15"):
        return False
    return addr.is_private


VIRTUAL_ADAPTER_KEYWORDS = (
    "vmware",
    "vmnet",
    "vethernet",
    "virtual",
    "hyper-v",
    "meta",
    "clash",
    "mihomo",
    "wireguard",
    "tailscale",
    "zerotier",
    "wsl",
    "docker",
    "loopback",
    "tap-",
    "tun",
)

_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


def _parse_ipconfig_adapters(ipconfig_text: str) -> list[tuple[str, list[str], bool]]:
    """按适配器段解析 ipconfig 文本，返回 [(adapter_name, ips, has_gateway), ...]。"""
    adapters: list[tuple[str, list[str], bool]] = []
    adapter_name = ""
    adapter_ips: list[str] = []
    has_gateway = False
    expecting_gateway_cont = False

    def _flush() -> None:
        if adapter_ips:
            adapters.append((adapter_name, list(adapter_ips), has_gateway))

    for raw_line in ipconfig_text.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        if not line[0].isspace() and line.endswith(":"):
            _flush()
            adapter_name = line[:-1].strip()
            adapter_ips = []
            has_gateway = False
            expecting_gateway_cont = False
            continue

        stripped = line.strip()
        lower_line = stripped.lower()
        if "ipv4" in lower_line and ":" in stripped:
            expecting_gateway_cont = False
            val = stripped.split(":", 1)[1]
            m = _IPV4_RE.search(val)
            if m and _is_valid_lan_ipv4(m.group(1)):
                adapter_ips.append(m.group(1))
        elif ("default gateway" in lower_line or "默认网关" in stripped) and ":" in stripped:
            val = stripped.split(":", 1)[1].strip()
            expecting_gateway_cont = True
            if val and val != "0.0.0.0":
                has_gateway = True
        elif expecting_gateway_cont:
            if ":" in stripped:
                expecting_gateway_cont = False
            elif stripped and stripped != "0.0.0.0":
                has_gateway = True

    _flush()
    return adapters


def rank_windows_ipconfig_ips(ipconfig_text: str) -> list[str]:
    """解析 ipconfig 文本并按物理局域网连通优先级排序有效 IPv4 列表。"""
    scored: list[tuple[int, str]] = []
    for adapter_name, adapter_ips, has_gateway in _parse_ipconfig_adapters(ipconfig_text):
        lower_name = adapter_name.lower()
        is_virtual = any(kw in lower_name for kw in VIRTUAL_ADAPTER_KEYWORDS)
        score = 0
        if not is_virtual:
            score += 100
        if has_gateway:
            score += 50
        if any(k in lower_name for k in ("wlan", "wi-fi", "wifi", "无线", "ethernet", "以太网")):
            score += 20
        for ip_str in adapter_ips:
            scored.append((score, ip_str))

    scored.sort(key=lambda item: item[0], reverse=True)
    ordered: list[str] = []
    for _score, ip_str in scored:
        if ip_str not in ordered:
            ordered.append(ip_str)
    return ordered


def _run_ipconfig_text() -> str:
    """执行 ipconfig 获取本机适配器文本输出（非 Windows 或异常时返回空串）。"""
    if os.name != "nt":
        return ""
    try:
        proc = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            timeout=3,
            creationflags=0x08000000,
        )
        raw = proc.stdout
        for enc in ("utf-8", "gbk", "cp437"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")
    except Exception:
        return ""


def _detect_windows_ipconfig_ips(ipconfig_text: str | None = None) -> list[str]:
    text = _run_ipconfig_text() if ipconfig_text is None else ipconfig_text
    return rank_windows_ipconfig_ips(text) if text else []


def detect_windows_hotspot_ips(ipconfig_text: str) -> list[str]:
    """从 ipconfig 文本中识别 Windows 移动热点 / ICS 虚拟网卡私有 IPv4。"""
    hotspot_net = ipaddress.IPv4Network("192.168.137.0/24")
    hotspot_kw = ("local area connection*", "本地连接*", "wi-fi direct virtual")
    matched: list[str] = []
    for adapter_name, adapter_ips, _has_gateway in _parse_ipconfig_adapters(ipconfig_text):
        lower_name = adapter_name.lower()
        name_is_hotspot = any(kw in lower_name for kw in hotspot_kw)
        for ip_str in adapter_ips:
            try:
                addr = ipaddress.IPv4Address(ip_str)
            except ipaddress.AddressValueError:
                continue
            if (name_is_hotspot or addr in hotspot_net) and ip_str not in matched:
                matched.append(ip_str)

    matched.sort(key=lambda ip: (0 if ip == "192.168.137.1" else 1))
    return matched


def detect_active_windows_hotspot_ips(ipconfig_text: str | None = None) -> list[str]:
    """探测当前 Windows 系统的移动热点私网 IP 列表。"""
    text = _run_ipconfig_text() if ipconfig_text is None else ipconfig_text
    return detect_windows_hotspot_ips(text) if text else []


def select_safe_bind_host(
    requested_host: str | None,
    primary_ip: str,
    all_lan_ips: list[str],
    hotspot_ips: list[str] | None = None,
) -> tuple[str, str, str]:
    """
    安全收敛监听绑定地址：默认禁用 0.0.0.0 / :: 全网口暴露。
    """
    raw = (requested_host or "").strip()
    lower_raw = raw.lower()
    resolved_hotspots = detect_active_windows_hotspot_ips() if hotspot_ips is None else list(hotspot_ips)
    valid_hotspots = [ip for ip in resolved_hotspots if _is_valid_lan_ipv4(ip)]

    if lower_raw in ("", "auto"):
        if valid_hotspots:
            target = valid_hotspots[0]
            return target, target, f"仅绑定移动热点 {target}（校园网已隔离）"
        candidate = (primary_ip or "").strip()
        if not candidate or candidate in ("0.0.0.0", "::"):
            candidate = next((ip for ip in all_lan_ips if ip and ip not in ("0.0.0.0", "::")), "127.0.0.1")
        if candidate == "127.0.0.1":
            return "127.0.0.1", "127.0.0.1", "仅绑定本机回环 127.0.0.1（未探测到局域网私网网卡）"
        return candidate, candidate, f"仅绑定单一网卡 {candidate}（已禁用 0.0.0.0 暴露）"

    if raw in ("0.0.0.0", "::", "[::]"):
        adv = primary_ip if (primary_ip and primary_ip not in ("0.0.0.0", "::")) else "127.0.0.1"
        return raw.strip("[]"), adv, f"全网卡监听 {raw}（校园网不推荐）"

    return raw, raw, f"仅绑定指定地址 {raw}"


def detect_lan_ips(ipconfig_text: str | None = None) -> tuple[str, list[str]]:
    """探测本机主局域网 IPv4 及全部可用私网 IPv4 列表（优先物理网卡与默认网关）。"""
    collected: list[str] = []

    # 1. Windows 优先从 ipconfig 解析带默认网关的物理网卡 IP（避免被 Clash Tun 或 VMnet8 抢占主 IP）
    for ip_str in _detect_windows_ipconfig_ips(ipconfig_text=ipconfig_text):
        if ip_str not in collected:
            collected.append(ip_str)

    # 2. 跨平台默认路由 UDP 探测
    for probe_target in (("223.5.5.5", 80), ("8.8.8.8", 80), ("192.168.1.1", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(probe_target)
            cand = sock.getsockname()[0]
            if _is_valid_lan_ipv4(cand) and cand not in collected:
                # 若尚未识别出物理网卡 IP，则将直连探测结果置于首位
                if not collected:
                    collected.insert(0, cand)
                else:
                    collected.append(cand)
                break
        except OSError:
            pass
        finally:
            sock.close()

    # 3. 兜底枚举本机全部私网 IP
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip_str = str(info[4][0])
            if _is_valid_lan_ipv4(ip_str) and ip_str not in collected:
                collected.append(ip_str)
    except OSError:
        pass

    if not collected:
        collected.append("127.0.0.1")
    return (collected[0], collected)


def _load_cryptography():
    """按需导入 cryptography，未安装时返回 None。"""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

        return x509, hashes, serialization, rsa, ExtendedKeyUsageOID, NameOID
    except ImportError:
        return None


def _cert_time_utc(cert, attr_base: str) -> datetime:
    """兼容 cryptography <42 与 >=42 读取证书生效/过期 UTC 时间。"""
    val = getattr(cert, f"{attr_base}_utc", None)
    if val is None:
        val = getattr(cert, attr_base)
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
    return val


def restrict_file_permissions(path: Path) -> None:
    """收敛私钥或凭据文件访问权限为仅当前用户可读写。"""
    try:
        if os.name != "nt":
            os.chmod(path, 0o600)
            return
        user_name = os.environ.get("USERNAME", "").strip()
        if not user_name:
            return
        user_domain = os.environ.get("USERDOMAIN", "").strip()
        principal = f"{user_domain}\\{user_name}" if user_domain else user_name
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{principal}:F"],
            capture_output=True,
            timeout=3,
            creationflags=0x08000000,
        )
    except Exception:
        pass


def _can_reuse_certs(
    ca_cert_pem: Path,
    ca_key_pem: Path,
    ca_cert_der: Path,
    server_cert_pem: Path,
    server_key_pem: Path,
    san_meta_path: Path,
    required_ips: list[str],
    x509_mod,
    serialization_mod,
) -> bool:
    """检查已有 Root CA 与叶证书是否覆盖真实 SAN IP、公私钥配对且在有效期内。"""
    paths = (ca_cert_pem, ca_key_pem, ca_cert_der, server_cert_pem, server_key_pem, san_meta_path)
    if not all(p.is_file() for p in paths):
        return False
    try:
        meta = json.loads(san_meta_path.read_text(encoding="utf-8"))
        recorded_ips = set(str(x) for x in meta.get("ips", []))
        if not set(required_ips).issubset(recorded_ips):
            return False

        cert = x509_mod.load_pem_x509_certificate(server_cert_pem.read_bytes())
        ca_cert = x509_mod.load_pem_x509_certificate(ca_cert_pem.read_bytes())
        srv_key = serialization_mod.load_pem_private_key(server_key_pem.read_bytes(), password=None)
        if cert.public_key().public_numbers() != srv_key.public_key().public_numbers():
            return False

        san_ext = cert.extensions.get_extension_for_class(x509_mod.SubjectAlternativeName).value
        actual_san = {str(ip) for ip in san_ext.get_values_for_type(x509_mod.IPAddress)}
        actual_san |= {str(dns) for dns in san_ext.get_values_for_type(x509_mod.DNSName)}
        if not set(required_ips).issubset(actual_san):
            return False

        now = datetime.now(timezone.utc)
        if _cert_time_utc(cert, "not_valid_before") > now or _cert_time_utc(ca_cert, "not_valid_before") > now:
            return False
        if _cert_time_utc(cert, "not_valid_after") <= now + timedelta(days=30):
            return False
        if _cert_time_utc(ca_cert, "not_valid_after") <= now + timedelta(days=60):
            return False
        return True
    except Exception:
        return False


def ensure_local_certs(
    cert_dir: Path,
    lan_ips: Iterable[str] | None = None,
) -> CertBundle | None:
    """确保指定目录下存在覆盖当前局域网 IP 的本地 Root CA 与 SAN 叶证书。"""
    crypto = _load_cryptography()
    if crypto is None:
        return None
    x509, hashes, serialization, rsa, ExtendedKeyUsageOID, NameOID = crypto

    if lan_ips is None:
        _, resolved_ips = detect_lan_ips()
    else:
        resolved_ips = []
        for item in lan_ips:
            s = str(item).strip()
            if s and s not in resolved_ips:
                resolved_ips.append(s)
        if not resolved_ips:
            resolved_ips = ["127.0.0.1"]

    if "127.0.0.1" not in resolved_ips:
        resolved_ips.append("127.0.0.1")

    cert_dir = Path(cert_dir)
    cert_dir.mkdir(parents=True, exist_ok=True)
    ca_cert_pem = cert_dir / "ca_cert.pem"
    ca_key_pem = cert_dir / "ca_key.pem"
    ca_cert_der = cert_dir / "ca_cert.crt"
    server_cert_pem = cert_dir / "server_cert.pem"
    server_key_pem = cert_dir / "server_key.pem"
    san_meta_path = cert_dir / "san_ips.json"

    if _can_reuse_certs(
        ca_cert_pem,
        ca_key_pem,
        ca_cert_der,
        server_cert_pem,
        server_key_pem,
        san_meta_path,
        resolved_ips,
        x509,
        serialization,
    ):
        return CertBundle(
            ca_cert_pem=ca_cert_pem,
            ca_cert_der=ca_cert_der,
            server_cert_pem=server_cert_pem,
            server_key_pem=server_key_pem,
            san_ips=resolved_ips,
            server_cert_sha256=compute_pem_cert_sha256(server_cert_pem),
        )

    now = datetime.now(timezone.utc)
    # 1. 加载或生成 10 年有效期的本地 Root CA（保持同一 CA 避免 iPhone 重复安装）
    ca_cert = None
    ca_key = None
    if ca_cert_pem.is_file() and ca_key_pem.is_file() and ca_cert_der.is_file():
        try:
            loaded_ca = x509.load_pem_x509_certificate(ca_cert_pem.read_bytes())
            if _cert_time_utc(loaded_ca, "not_valid_after") > now + timedelta(days=60):
                loaded_key = serialization.load_pem_private_key(
                    ca_key_pem.read_bytes(), password=None
                )
                if loaded_ca.public_key().public_numbers() == loaded_key.public_key().public_numbers():
                    ca_cert = loaded_ca
                    ca_key = loaded_key
        except Exception:
            ca_cert = None
            ca_key = None

    if ca_cert is None or ca_key is None:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_subject = x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ConvenientBox"),
                x509.NameAttribute(NameOID.COMMON_NAME, "ConvenientBox AirMouse Local CA"),
            ]
        )
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(ca_subject)
            .issuer_name(ca_subject)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )
        ca_key_pem.write_bytes(
            ca_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        restrict_file_permissions(ca_key_pem)
        ca_cert_pem.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
        ca_cert_der.write_bytes(ca_cert.public_bytes(serialization.Encoding.DER))

    # 2. 用该 Root CA 签发 365 天叶证书（符合 iOS 13+ <=825 天及 SAN IP 要求）
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ConvenientBox"),
            x509.NameAttribute(NameOID.COMMON_NAME, resolved_ips[0]),
        ]
    )
    san_entries: list[x509.GeneralName] = [x509.DNSName("localhost")]
    for ip_str in resolved_ips:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        except ValueError:
            san_entries.append(x509.DNSName(ip_str))

    server_cert = (
        x509.CertificateBuilder()
        .subject_name(server_subject)
        .issuer_name(ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    server_key_pem.write_bytes(
        server_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    restrict_file_permissions(server_key_pem)
    server_cert_pem.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    san_meta_path.write_text(
        json.dumps({"ips": resolved_ips}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return CertBundle(
        ca_cert_pem=ca_cert_pem,
        ca_cert_der=ca_cert_der,
        server_cert_pem=server_cert_pem,
        server_key_pem=server_key_pem,
        san_ips=resolved_ips,
        server_cert_sha256=compute_pem_cert_sha256(server_cert_pem),
    )
