import argparse
import base64
import concurrent.futures
import contextlib
import hashlib
import html
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import statistics
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from pathlib import Path

try:
    import yaml
except ImportError:  # 本地只运行脚本、尚未安装 MkDocs 依赖时仍可处理 URI/Base64 源
    yaml = None

# ==========================================
# 1. 节点来源
# ==========================================
# 前面的来源本身就做了真实代理转发检测或持续测速，优先给它们更多复检名额。
# 后面的来源只作为补充池；无论上游如何标注，最终仍必须通过本脚本的端到端检测。
NODE_SOURCES = [
    "https://raw.githubusercontent.com/nostalume/FreeNodes/main/nodes/v2ray.txt",
    "https://735754647.github.io/Free-Nodes/v2ray-raw.txt",
    "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/stable/v2ray-base64-0001.txt",
    "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/stable/v2ray-base64-0002.txt",
    "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/v2ray-base64.txt",
    "https://raw.githubusercontent.com/free18/v2ray/refs/heads/main/v.txt",
    "https://raw.githubusercontent.com/dongchengjie/airport/refs/heads/main/subs/merged/tested_within.yaml",
    "https://raw.githubusercontent.com/freenodess/freenodess/main/nodes/v2ray-base64.txt",
    "https://raw.githubusercontent.com/morpheusadam/v2ray-config/main/subs/bundles/best.txt",
    "https://raw.githubusercontent.com/trikiman/vlessfilter/main/subs/all.txt",
    "https://raw.githubusercontent.com/anaer/Sub/main/clash.yaml",
    "https://raw.githubusercontent.com/Pawdroid/Free-servers/main/sub",
    "https://raw.githubusercontent.com/ermaozi/get_subscribe/main/subscribe/v2ray.txt",
    "https://raw.githubusercontent.com/mrdevmohamed/v2ray-configs/main/Sub1.txt",
    "https://raw.githubusercontent.com/MustafaBaqer/VestraNet-Nodes/main/protocols/vless.txt",
    "https://raw.githubusercontent.com/Epodonios/v2ray-configs/main/Splitted-By-Protocol/vless.txt",
]
PREFERRED_SOURCES = frozenset(NODE_SOURCES[:7])
SOURCE_PRIORITY = {source_url: index for index, source_url in enumerate(NODE_SOURCES)}

POSTS_DIR = "docs/nodes/posts"
PASSWORD_FILE = "scripts/passwords.json"
MAX_NODES = 12
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_NODES_PER_SOURCE = 600
MAX_PROBE_CANDIDATES = 600
PREFERRED_SOURCE_PROBE_QUOTA = 65
FALLBACK_SOURCE_PROBE_QUOTA = 15
FETCH_WORKERS = 6
PROBE_WORKERS = 48
PROBE_TIMEOUT_SECONDS = 6.0
PROBE_ATTEMPTS = 3
MIN_VERIFIED_NODES = 3
MAX_PROBE_RESPONSE_BYTES = 128 * 1024
PROBE_TARGETS = (
    ("www.cloudflare.com", 80, "/cdn-cgi/trace", (b"fl=", b"ip=", b"colo=")),
    ("www.gstatic.com", 80, "/generate_204", (b"204 No Content",)),
    ("example.com", 80, "/", (b"Example Domain",)),
)

URI_SCHEMES = ("vmess", "vless", "trojan", "ss", "hysteria2", "hy2")
URI_PATTERN = re.compile(
    rf"(?i)(?:{'|'.join(URI_SCHEMES)})://[^\s<>\"']+"
)
TRUTHY_VALUES = {"1", "true", "yes", "on"}
LEGACY_SS_CIPHERS = {
    "aes-128-cfb", "aes-192-cfb", "aes-256-cfb", "aes-128-ctr",
    "aes-192-ctr", "aes-256-ctr", "rc4-md5", "chacha20", "salsa20",
}


@dataclass
class FetchResult:
    index: int
    source_url: str
    content: str = ""
    used_url: str = ""
    errors: list[str] = field(default_factory=list)


@dataclass
class NodeCandidate:
    uri: str
    scheme: str
    host: str
    port: int
    identity: str
    signature: str
    sources: set[str] = field(default_factory=set)
    successful_probes: int = 0
    latency_ms: float = float("inf")
    resolved_ip: str = ""
    probe_error: str = ""

    @property
    def dedupe_key(self):
        return self.scheme, self.host.lower(), self.port, self.identity, self.signature

def get_today_password(date_str, password_file=PASSWORD_FILE):
    """读取当天密码，如果没预设，默认用 MMDD"""
    if os.path.exists(password_file):
        with open(password_file, "r", encoding="utf-8") as f:
            pwd_dict = json.load(f)
            return pwd_dict.get(date_str, date_str[5:].replace("-", ""))
    return date_str[5:].replace("-", "")

def _decode_base64_bytes(value):
    value = re.sub(r"\s+", "", value)
    if not value:
        raise ValueError("empty base64 value")
    value += "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value.encode("ascii"))


def _decode_base64_text(value):
    return _decode_base64_bytes(value).decode("utf-8-sig")


def _format_host(host):
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _github_raw_fallbacks(url):
    """生成 raw.githubusercontent.com 的可用备用地址。"""
    urls = [url]
    parsed = urllib.parse.urlsplit(url)
    if parsed.hostname != "raw.githubusercontent.com":
        return urls

    parts = parsed.path.lstrip("/").split("/")
    if len(parts) >= 4:
        owner, repo, ref = parts[:3]
        file_path = "/".join(parts[3:])
        jsdelivr = (
            "https://fastly.jsdelivr.net/gh/"
            f"{urllib.parse.quote(owner)}/{urllib.parse.quote(repo)}@"
            f"{urllib.parse.quote(ref)}/{urllib.parse.quote(file_path, safe='/')}"
        )
        urls.append(jsdelivr)
    urls.append(f"https://ghproxy.net/{url}")
    return urls


def fetch_from_url(index, url):
    """限量下载单个来源；直连失败后尝试正确格式的 GitHub CDN 地址。"""
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; ChrisTalkNodeBuilder/2.0)",
        "Accept": "text/plain, application/yaml, */*",
        "Accept-Encoding": "identity",
        "Cache-Control": "no-cache",
    }
    result = FetchResult(index=index, source_url=url)

    for candidate_url in _github_raw_fallbacks(url):
        for attempt in range(2):
            try:
                req = urllib.request.Request(candidate_url, headers=headers)
                with urllib.request.urlopen(req, timeout=12) as response:
                    payload = response.read(MAX_SOURCE_BYTES + 1)
                if len(payload) > MAX_SOURCE_BYTES:
                    raise ValueError(f"响应超过 {MAX_SOURCE_BYTES // 1024 // 1024} MiB 限制")
                if not payload.strip():
                    raise ValueError("响应为空")
                try:
                    result.content = payload.decode("utf-8-sig")
                except UnicodeDecodeError:
                    result.content = payload.decode("utf-8", errors="replace")
                result.used_url = candidate_url
                return result
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc:
                result.errors.append(f"{candidate_url}: {type(exc).__name__}: {str(exc)[:160]}")
                if attempt == 0:
                    time.sleep(0.25)
    return result


def _transport_query(proxy):
    params = {}
    network = str(proxy.get("network") or "tcp").lower()
    params["type"] = network

    server_name = proxy.get("servername") or proxy.get("sni")
    if server_name:
        params["sni"] = str(server_name)
    if proxy.get("client-fingerprint"):
        params["fp"] = str(proxy["client-fingerprint"])
    if proxy.get("flow"):
        params["flow"] = str(proxy["flow"])

    reality = proxy.get("reality-opts") or {}
    if reality:
        params["security"] = "reality"
        if reality.get("public-key"):
            params["pbk"] = str(reality["public-key"])
        if reality.get("short-id"):
            params["sid"] = str(reality["short-id"])
    elif proxy.get("tls"):
        params["security"] = "tls"
    else:
        params["security"] = "none"

    if proxy.get("skip-cert-verify"):
        params["insecure"] = "1"

    if network == "ws":
        ws_opts = proxy.get("ws-opts") or {}
        if ws_opts.get("path"):
            params["path"] = str(ws_opts["path"])
        headers = ws_opts.get("headers") or {}
        host_header = headers.get("Host") or headers.get("host")
        if host_header:
            params["host"] = str(host_header)
    elif network == "grpc":
        grpc_opts = proxy.get("grpc-opts") or {}
        service_name = grpc_opts.get("grpc-service-name") or grpc_opts.get("service-name")
        if service_name:
            params["serviceName"] = str(service_name)
    elif network == "http":
        http_opts = proxy.get("http-opts") or {}
        if http_opts.get("path"):
            path_value = http_opts["path"]
            params["path"] = str(path_value[0] if isinstance(path_value, list) else path_value)

    return params


def _clash_proxy_to_uri(proxy):
    """把常见 Clash 节点安全转换为分享 URI；未知或依赖插件的类型直接跳过。"""
    if not isinstance(proxy, dict):
        return None
    scheme = str(proxy.get("type") or "").lower()
    server = str(proxy.get("server") or "").strip()
    name = str(proxy.get("name") or scheme or "node")
    try:
        port = int(proxy.get("port"))
    except (TypeError, ValueError):
        return None
    if not server or not (1 <= port <= 65535):
        return None

    endpoint = f"{_format_host(server)}:{port}"
    fragment = urllib.parse.quote(name, safe="")

    if scheme == "vmess":
        ws_opts = proxy.get("ws-opts") or {}
        grpc_opts = proxy.get("grpc-opts") or {}
        headers = ws_opts.get("headers") or {}
        config = {
            "v": "2",
            "ps": name,
            "add": server,
            "port": str(port),
            "id": str(proxy.get("uuid") or ""),
            "aid": str(proxy.get("alterId") or 0),
            "scy": str(proxy.get("cipher") or "auto"),
            "net": str(proxy.get("network") or "tcp"),
            "type": "none",
            "host": str(headers.get("Host") or headers.get("host") or ""),
            "path": str(
                ws_opts.get("path")
                or grpc_opts.get("grpc-service-name")
                or grpc_opts.get("service-name")
                or ""
            ),
            "tls": "tls" if proxy.get("tls") else "",
            "sni": str(proxy.get("servername") or proxy.get("sni") or ""),
            "fp": str(proxy.get("client-fingerprint") or ""),
            "allowInsecure": "1" if proxy.get("skip-cert-verify") else "0",
        }
        encoded = base64.b64encode(
            json.dumps(config, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        return f"vmess://{encoded}"

    if scheme == "vless":
        user_id = str(proxy.get("uuid") or "").strip()
        params = {"encryption": "none", **_transport_query(proxy)}
        query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        return f"vless://{urllib.parse.quote(user_id, safe='')}@{endpoint}?{query}#{fragment}"

    if scheme == "trojan":
        password = str(proxy.get("password") or "")
        params = _transport_query(proxy)
        query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        return f"trojan://{urllib.parse.quote(password, safe='')}@{endpoint}?{query}#{fragment}"

    if scheme == "ss" and not proxy.get("plugin"):
        method = str(proxy.get("cipher") or "")
        password = str(proxy.get("password") or "")
        user_info = base64.urlsafe_b64encode(f"{method}:{password}".encode("utf-8")).decode("ascii").rstrip("=")
        return f"ss://{user_info}@{endpoint}#{fragment}"

    if scheme in {"hysteria2", "hy2"}:
        password = str(proxy.get("password") or proxy.get("auth") or "")
        params = {}
        if proxy.get("sni"):
            params["sni"] = str(proxy["sni"])
        if proxy.get("skip-cert-verify"):
            params["insecure"] = "1"
        query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        suffix = f"?{query}" if query else ""
        return f"hysteria2://{urllib.parse.quote(password, safe='')}@{endpoint}{suffix}#{fragment}"

    return None


def extract_node_uris(content):
    """同时识别明文分享链接、整体 Base64 订阅和 Clash YAML。"""
    found = [match.group(0).rstrip(",;") for match in URI_PATTERN.finditer(content)]

    compact = re.sub(r"\s+", "", content.strip())
    if not found and len(compact) >= 32 and re.fullmatch(r"[A-Za-z0-9_+/=-]+", compact):
        try:
            decoded = _decode_base64_text(compact)
            if len(decoded.encode("utf-8")) <= MAX_SOURCE_BYTES:
                found.extend(match.group(0).rstrip(",;") for match in URI_PATTERN.finditer(decoded))
        except (ValueError, UnicodeDecodeError, UnicodeEncodeError):
            pass

    if yaml is not None and re.search(r"(?m)^proxies\s*:\s*$", content):
        try:
            document = yaml.safe_load(content)
            proxies = document.get("proxies", []) if isinstance(document, dict) else []
            for proxy in proxies:
                uri = _clash_proxy_to_uri(proxy)
                if uri:
                    found.append(uri)
        except yaml.YAMLError as exc:
            print(f"    ⚠️ Clash YAML 解析失败: {str(exc).splitlines()[0][:160]}")

    # 保留上游顺序，同时去掉同一来源中的逐字重复项。
    return list(dict.fromkeys(found))


def _valid_public_host(host):
    if not host or len(host) > 253 or re.search(r"[\s<>\x00-\x1f]", host):
        return False
    normalized = host.rstrip(".").lower()
    if normalized == "localhost" or normalized.endswith(".local"):
        return False
    try:
        return ipaddress.ip_address(normalized).is_global
    except ValueError:
        try:
            normalized.encode("idna")
        except UnicodeError:
            return False
        return "." in normalized and all(normalized.split("."))


def _query_dict(query):
    return {
        key.lower(): value
        for key, value in urllib.parse.parse_qsl(query, keep_blank_values=True)
    }


def _contains_insecure_flag(values):
    return any(
        values.get(key, "").strip().lower() in TRUTHY_VALUES
        for key in ("insecure", "allowinsecure", "skip-cert-verify")
    )


def _parse_ss_uri(uri):
    main = uri[5:].split("#", 1)[0]
    main, _, query = main.partition("?")
    if "plugin=" in query.lower():
        return None

    try:
        if "@" in main:
            user_part, endpoint = main.rsplit("@", 1)
            try:
                credentials = _decode_base64_text(user_part)
            except (ValueError, UnicodeDecodeError, UnicodeEncodeError):
                credentials = urllib.parse.unquote(user_part)
        else:
            decoded = _decode_base64_text(main)
            credentials, endpoint = decoded.rsplit("@", 1)

        if ":" not in credentials:
            return None
        method, password = credentials.split(":", 1)
        endpoint_parts = urllib.parse.urlsplit(f"//{endpoint}")
        host = endpoint_parts.hostname or ""
        port = endpoint_parts.port
    except (ValueError, UnicodeDecodeError, UnicodeEncodeError):
        return None

    method = method.lower().strip()
    if (
        not password
        or method in LEGACY_SS_CIPHERS
        or not port
        or not (1 <= port <= 65535)
        or not _valid_public_host(host)
    ):
        return None
    signature = json.dumps({"method": method, "query": _query_dict(query)}, sort_keys=True)
    return NodeCandidate(uri, "ss", host, port, f"{method}:{password}", signature)


def parse_node_uri(uri):
    """解析并执行结构、安全性校验；不信任节点备注和上游标签。"""
    uri = uri.strip()
    scheme = uri.split(":", 1)[0].lower()
    if scheme == "ss":
        return _parse_ss_uri(uri)

    if scheme == "vmess":
        try:
            payload = uri[len("vmess://"):].split("#", 1)[0]
            config = json.loads(_decode_base64_text(payload))
            host = str(config.get("add") or "").strip()
            port = int(config.get("port"))
            user_id = str(config.get("id") or "").strip()
            uuid.UUID(user_id)
        except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError, UnicodeEncodeError):
            return None
        if not _valid_public_host(host) or not (1 <= port <= 65535):
            return None
        if str(config.get("allowInsecure", "")).lower() in TRUTHY_VALUES:
            return None
        normalized = {key: value for key, value in config.items() if key != "ps"}
        signature = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return NodeCandidate(uri, scheme, host, port, user_id, signature)

    if scheme not in {"vless", "trojan", "hysteria2", "hy2"}:
        return None
    try:
        parsed = urllib.parse.urlsplit(uri)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return None
    if not port or not (1 <= port <= 65535) or not _valid_public_host(host):
        return None

    query = _query_dict(parsed.query)
    if _contains_insecure_flag(query):
        return None

    if scheme == "vless":
        identity = urllib.parse.unquote(parsed.username or "")
        try:
            uuid.UUID(identity)
        except ValueError:
            return None
        security = query.get("security", "none").lower()
        if query.get("pbk") and security != "reality":
            return None
        if security == "reality" and (not query.get("pbk") or not query.get("sni")):
            return None
    elif scheme == "trojan":
        identity = urllib.parse.unquote(parsed.username or "")
        if not identity:
            return None
    else:
        identity = urllib.parse.unquote(parsed.username or "")
        if parsed.password:
            identity += f":{urllib.parse.unquote(parsed.password)}"
        if not identity:
            return None

    signature = urllib.parse.urlencode(sorted(query.items()), quote_via=urllib.parse.quote)
    return NodeCandidate(uri, scheme, host, port, identity, signature)


def _resolve_public_endpoints(host, port):
    results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    endpoints = []
    seen = set()
    for family, socktype, proto, _, sockaddr in results:
        ip_text = sockaddr[0].split("%", 1)[0]
        ip_value = ipaddress.ip_address(ip_text)
        # 任何私网/环回/保留地址都拒绝，避免不可信来源借测速探测运行器内网。
        if not ip_value.is_global:
            return []
        key = family, sockaddr
        if key not in seen:
            seen.add(key)
            endpoints.append((family, socktype, proto, sockaddr, ip_text))
    return endpoints


def _recv_exact(sock, size):
    chunks = []
    remaining = size
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("连接提前关闭")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _recv_until(sock, marker, limit=64 * 1024):
    data = bytearray()
    while marker not in data:
        chunk = sock.recv(min(4096, limit - len(data)))
        if not chunk:
            raise ConnectionError("连接提前关闭")
        data.extend(chunk)
        if len(data) >= limit:
            raise ValueError("响应头过大")
    return bytes(data)


def _websocket_frame(payload, opcode=0x2):
    """客户端 WebSocket 帧必须带掩码。"""
    mask = os.urandom(4)
    length = len(payload)
    if length < 126:
        header = bytes((0x80 | opcode, 0x80 | length))
    elif length <= 0xFFFF:
        header = bytes((0x80 | opcode, 0x80 | 126)) + struct.pack("!H", length)
    else:
        header = bytes((0x80 | opcode, 0x80 | 127)) + struct.pack("!Q", length)
    masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    return header + mask + masked


def _read_websocket_payload(sock, expected_markers):
    payloads = []
    total = 0
    while total < MAX_PROBE_RESPONSE_BYTES:
        first, second = _recv_exact(sock, 2)
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", _recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _recv_exact(sock, 8))[0]
        if length > MAX_PROBE_RESPONSE_BYTES - total:
            raise ValueError("WebSocket 响应过大")
        mask = _recv_exact(sock, 4) if second & 0x80 else b""
        payload = _recv_exact(sock, length)
        if mask:
            payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        if opcode == 0x8:
            break
        if opcode == 0x9:
            sock.sendall(_websocket_frame(payload, opcode=0xA))
            continue
        if opcode in {0x0, 0x1, 0x2}:
            payloads.append(payload)
            total += len(payload)
            combined = b"".join(payloads)
            if b"HTTP/" in combined and all(marker in combined for marker in expected_markers):
                return combined
    return b"".join(payloads)


def _probe_settings(candidate):
    if candidate.scheme not in {"vless", "trojan"}:
        raise NotImplementedError("当前无法对该协议做无客户端端到端检测")

    parsed = urllib.parse.urlsplit(candidate.uri)
    query = _query_dict(parsed.query)
    network = query.get("type", "tcp").lower()
    if network not in {"tcp", "ws"}:
        raise NotImplementedError(f"暂不支持 {network} 传输的端到端检测")
    if query.get("flow"):
        raise NotImplementedError("暂不支持 XTLS flow 的端到端检测")

    default_security = "tls" if candidate.scheme == "trojan" else "none"
    security = query.get("security", default_security).lower()
    if security == "reality":
        raise NotImplementedError("REALITY 必须由完整客户端检测")
    if security not in {"none", "tls"}:
        raise NotImplementedError(f"暂不支持 {security} 安全层")

    ws_host = (query.get("host") or query.get("sni") or candidate.host).split(",", 1)[0].strip()
    server_name = (query.get("sni") or ws_host or candidate.host).strip()
    ws_path = query.get("path") or "/"
    if not ws_path.startswith("/"):
        ws_path = f"/{ws_path}"
    return network, security == "tls", server_name, ws_host, ws_path


def _open_probe_socket(candidate, network, use_tls, server_name, ws_host, ws_path):
    endpoints = _resolve_public_endpoints(candidate.host, candidate.port)
    if not endpoints:
        raise OSError("DNS 返回了非公网地址")

    last_error = OSError("连接失败")
    for family, socktype, proto, sockaddr, ip_text in endpoints:
        sock = None
        try:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(PROBE_TIMEOUT_SECONDS)
            sock.connect(sockaddr)
            candidate.resolved_ip = ip_text

            if use_tls:
                context = ssl.create_default_context()
                if network == "ws":
                    context.set_alpn_protocols(["http/1.1"])
                sock = context.wrap_socket(sock, server_hostname=server_name)
                sock.settimeout(PROBE_TIMEOUT_SECONDS)

            if network == "ws":
                key = base64.b64encode(os.urandom(16)).decode("ascii")
                request = (
                    f"GET {ws_path} HTTP/1.1\r\n"
                    f"Host: {ws_host}\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\n"
                    "Sec-WebSocket-Version: 13\r\n"
                    "User-Agent: Mozilla/5.0\r\n\r\n"
                ).encode("ascii")
                sock.sendall(request)
                response = _recv_until(sock, b"\r\n\r\n")
                header_block = response.split(b"\r\n\r\n", 1)[0]
                status_line = header_block.split(b"\r\n", 1)[0]
                expected_accept = base64.b64encode(
                    hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
                ).decode("ascii")
                headers = {}
                for line in header_block.split(b"\r\n")[1:]:
                    name, separator, value = line.partition(b":")
                    if separator:
                        headers[name.decode("latin-1").strip().lower()] = value.decode("latin-1").strip()
                if b" 101 " not in status_line or headers.get("sec-websocket-accept") != expected_accept:
                    raise ConnectionError("WebSocket 握手失败")
            return sock
        except (OSError, ValueError, ssl.SSLError) as exc:
            last_error = exc
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    raise last_error


def _proxy_request(candidate, target_host, target_port, target_path):
    target = target_host.encode("idna")
    if len(target) > 255:
        raise ValueError("探测域名过长")
    domain_address = b"\x03" + bytes((len(target),)) + target
    port = struct.pack("!H", target_port)
    http_request = (
        f"GET {target_path} HTTP/1.1\r\n"
        f"Host: {target_host}\r\n"
        "Connection: close\r\n"
        "User-Agent: node-health-check/1.0\r\n\r\n"
    ).encode("ascii")

    if candidate.scheme == "vless":
        # VLESS 的目标顺序是 command + port + address type + address。
        request_header = b"\x00" + uuid.UUID(candidate.identity).bytes + b"\x00\x01" + port + domain_address
    else:
        # Trojan 沿用 SOCKS5 的 command + address type + address + port 顺序。
        password_hash = hashlib.sha224(candidate.identity.encode("utf-8")).hexdigest().encode("ascii")
        request_header = password_hash + b"\r\n\x01" + domain_address + port + b"\r\n"
    return request_header + http_request


def _read_proxy_response(sock, websocket, expected_markers):
    if websocket:
        data = _read_websocket_payload(sock, expected_markers)
    else:
        chunks = []
        total = 0
        while total < MAX_PROBE_RESPONSE_BYTES:
            chunk = sock.recv(min(8192, MAX_PROBE_RESPONSE_BYTES - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            combined = b"".join(chunks)
            if b"HTTP/" in combined and all(marker in combined for marker in expected_markers):
                break
        data = b"".join(chunks)
    if b"HTTP/" not in data:
        raise ConnectionError("代理未返回 HTTP 响应")
    if not all(marker in data for marker in expected_markers):
        raise ConnectionError("仅收到伪装站或回落页响应，代理转发未成功")
    return data


def _probe_proxy_once(candidate, target):
    network, use_tls, server_name, ws_host, ws_path = _probe_settings(candidate)
    target_host, target_port, target_path, expected_markers = target
    started = time.perf_counter()
    sock = _open_probe_socket(candidate, network, use_tls, server_name, ws_host, ws_path)
    try:
        payload = _proxy_request(candidate, target_host, target_port, target_path)
        sock.sendall(_websocket_frame(payload) if network == "ws" else payload)
        _read_proxy_response(sock, websocket=network == "ws", expected_markers=expected_markers)
        return (time.perf_counter() - started) * 1000
    finally:
        sock.close()


def probe_candidate(candidate):
    """通过节点本身访问公共站点；成功才算可用，不再把“端口开放”当作节点可用。"""
    try:
        _probe_settings(candidate)
    except (NotImplementedError, ValueError) as exc:
        candidate.probe_error = str(exc)
        return candidate

    latencies = []
    last_error = "端到端连接失败"
    for attempt in range(PROBE_ATTEMPTS):
        target = PROBE_TARGETS[attempt % len(PROBE_TARGETS)]
        try:
            latencies.append(_probe_proxy_once(candidate, target))
        except (OSError, ValueError, ssl.SSLError, TimeoutError) as exc:
            last_error = f"{type(exc).__name__}: {str(exc)[:100]}"

    candidate.successful_probes = len(latencies)
    if latencies:
        candidate.latency_ms = statistics.median(latencies)
    else:
        candidate.probe_error = last_error
    return candidate


def _stable_tiebreaker(candidate):
    return hashlib.sha256(candidate.uri.encode("utf-8")).hexdigest()


def _network_bucket(candidate):
    if not candidate.resolved_ip:
        return candidate.host.lower()
    ip_value = ipaddress.ip_address(candidate.resolved_ip)
    prefix = 24 if ip_value.version == 4 else 48
    return str(ipaddress.ip_network(f"{ip_value}/{prefix}", strict=False))


def _source_label(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.hostname == "raw.githubusercontent.com":
        parts = parsed.path.strip("/").split("/")
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"
    return parsed.hostname or url


def _build_probe_queue(candidates):
    """按来源配额构建检测队列，避免大源按顺序挤占全部测速名额。"""
    source_buckets = {source: [] for source in NODE_SOURCES}
    for candidate in candidates:
        for source in candidate.sources:
            if source in source_buckets:
                source_buckets[source].append(candidate)

    for bucket in source_buckets.values():
        bucket.sort(key=lambda item: (-len(item.sources), _stable_tiebreaker(item)))

    selected = []
    selected_keys = set()
    contributions = {}
    for source in NODE_SOURCES:
        quota = (
            PREFERRED_SOURCE_PROBE_QUOTA
            if source in PREFERRED_SOURCES
            else FALLBACK_SOURCE_PROBE_QUOTA
        )
        added = 0
        for candidate in source_buckets[source]:
            if candidate.dedupe_key in selected_keys:
                continue
            selected.append(candidate)
            selected_keys.add(candidate.dedupe_key)
            added += 1
            if added >= quota or len(selected) >= MAX_PROBE_CANDIDATES:
                break
        contributions[source] = added
        if len(selected) >= MAX_PROBE_CANDIDATES:
            return selected, contributions

    # 某些小源不足配额时，用高质量来源的剩余候选补满，但不重复节点。
    remainder = sorted(
        candidates,
        key=lambda item: (
            -sum(source in PREFERRED_SOURCES for source in item.sources),
            min(SOURCE_PRIORITY.get(source, len(SOURCE_PRIORITY)) for source in item.sources),
            -len(item.sources),
            _stable_tiebreaker(item),
        ),
    )
    for candidate in remainder:
        if candidate.dedupe_key in selected_keys:
            continue
        selected.append(candidate)
        selected_keys.add(candidate.dedupe_key)
        primary_source = min(
            candidate.sources,
            key=lambda source: SOURCE_PRIORITY.get(source, len(SOURCE_PRIORITY)),
        )
        contributions[primary_source] = contributions.get(primary_source, 0) + 1
        if len(selected) >= MAX_PROBE_CANDIDATES:
            break
    return selected, contributions


def _select_diverse_nodes(candidates):
    ordered = sorted(
        candidates,
        key=lambda item: (
            -item.successful_probes,
            -sum(source in PREFERRED_SOURCES for source in item.sources),
            -len(item.sources),
            item.latency_ms,
            _stable_tiebreaker(item),
        ),
    )
    selected = []
    host_counts = {}
    network_counts = {}
    scheme_counts = {}
    scheme_limit = max(8, MAX_NODES // 2)

    for enforce_scheme_limit in (True, False):
        for candidate in ordered:
            if candidate in selected:
                continue
            host_key = candidate.host.lower()
            network_key = _network_bucket(candidate)
            if host_counts.get(host_key, 0) >= 1 or network_counts.get(network_key, 0) >= 2:
                continue
            if enforce_scheme_limit and scheme_counts.get(candidate.scheme, 0) >= scheme_limit:
                continue
            selected.append(candidate)
            host_counts[host_key] = host_counts.get(host_key, 0) + 1
            network_counts[network_key] = network_counts.get(network_key, 0) + 1
            scheme_counts[candidate.scheme] = scheme_counts.get(candidate.scheme, 0) + 1
            if len(selected) >= MAX_NODES:
                return selected
    return selected


def fetch_and_clean_nodes():
    """抓取、解码、严格解析、去重，并进行真实代理出站检测。"""
    print(f"⏳ 正在并发抓取 {len(NODE_SOURCES)} 个公开节点源...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=FETCH_WORKERS) as executor:
        futures = [
            executor.submit(fetch_from_url, index, url)
            for index, url in enumerate(NODE_SOURCES)
        ]
        fetch_results = [future.result() for future in concurrent.futures.as_completed(futures)]
    fetch_results.sort(key=lambda item: item.index)

    parsed_by_key = {}
    extracted_total = 0
    successful_sources = 0

    for result in fetch_results:
        source_name = urllib.parse.urlsplit(result.source_url).path.strip("/").split("/")[0]
        if not result.content:
            last_error = result.errors[-1] if result.errors else "未知错误"
            print(f"  ❌ {source_name}: 抓取失败；{last_error}")
            continue
        successful_sources += 1
        uris = extract_node_uris(result.content)
        extracted_total += len(uris)
        print(
            f"  ✅ {source_name}: 提取 {len(uris)} 条"
            + ("（经备用地址）" if result.used_url != result.source_url else "")
        )

        for uri in uris[:MAX_NODES_PER_SOURCE]:
            candidate = parse_node_uri(uri)
            if not candidate:
                continue
            existing = parsed_by_key.get(candidate.dedupe_key)
            if existing:
                existing.sources.add(result.source_url)
            else:
                candidate.sources.add(result.source_url)
                parsed_by_key[candidate.dedupe_key] = candidate

    if successful_sources == 0:
        raise RuntimeError("所有节点源均抓取失败，已停止发布，避免生成错误文章")

    all_candidates = list(parsed_by_key.values())
    candidates = []
    for candidate in all_candidates:
        try:
            _probe_settings(candidate)
        except (NotImplementedError, ValueError):
            continue
        candidates.append(candidate)
    probeable_total = len(candidates)
    candidates, source_contributions = _build_probe_queue(candidates)
    source_mix = ", ".join(
        f"{_source_label(source)}:{count}"
        for source, count in source_contributions.items()
        if count
    )
    print(
        f"📦 共提取 {extracted_total} 条；严格解析和规范去重后 "
        f"{len(parsed_by_key)} 条，其中 {probeable_total} 条可做端到端检测，"
        f"本次按来源配额公平抽取 {len(candidates)} 条。"
    )
    print(f"🧭 检测队列来源分布：{source_mix}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=PROBE_WORKERS) as executor:
        checked = list(executor.map(probe_candidate, candidates))

    stable = [item for item in checked if item.successful_probes == PROBE_ATTEMPTS]
    intermittent = [item for item in checked if 0 < item.successful_probes < PROBE_ATTEMPTS]
    selected = _select_diverse_nodes(stable)

    print(
        f"🔎 真实代理出站检测：三目标全部通过 {len(stable)} 条，"
        f"未满三次而淘汰 {len(intermittent)} 条；"
        f"按延迟、主机和网络段去重后发布 {len(selected)} 条。"
    )
    if len(selected) < MIN_VERIFIED_NODES:
        raise RuntimeError(
            f"仅有 {len(selected)} 条节点通过真实代理检测（要求至少 {MIN_VERIFIED_NODES} 条），"
            "已停止发布并保留上一期文章"
        )
    return "\n".join(item.uri for item in selected)

def _local_post_marker(post_date):
    return f"<!-- local-node-speedtest {post_date.isoformat()} -->"


def _render_markdown(post_date, password, nodes_text, *, local_tested=False):
    today_str = post_date.isoformat()
    today_cn = post_date.strftime("%Y年%m月%d日")
    local_marker = f"\n{_local_post_marker(post_date)}\n" if local_tested else ""
    filtering_description = (
        f"格式和安全检查，两轮下载测速均达到 {LOCAL_MIN_DOWNLOAD_MBPS:g} Mbps"
        if local_tested else "格式、安全性与三站点真实代理出站筛选"
    )
    # 节点来自不受信任的第三方，先转义再嵌入 textarea。
    nodes_html = html.escape(nodes_text, quote=False)
    # 使用 JSON 字符串字面量，并转义可能终止 HTML script 元素的字符。
    password_js = json.dumps(password, ensure_ascii=False).replace("<", "\\u003c")

    # 构建高转化 Markdown 文章模板
    md_content = f"""---
date: {today_str}
categories:
  - 免费节点
---
{local_marker}
# 【免费节点】{today_cn}自动预筛选节点分享 | 每日更新密码解锁

> **⚠️ 使用须知与重要提醒：**
> 为防止爬虫批量抓取、保障真正粉丝的节点使用体验与速度，本站**不提供长期订阅链接**。
> 所有免费节点均为**独立单节点**，已经过{filtering_description}，仍可能因地区网络差异或上游变动而失效。请务必观看**今日 YouTube 视频**获取专属查看口令！

<!-- more -->

---

## 一、 🚀 稳定机场与自建节点 VPS 推荐（省心翻墙首选）

如果你厌倦了每天寻找免费节点、忍受不稳定和限速，强烈推荐使用以下博主长期精选的高速 VPS 与优质专线。无论是自己搭建节点还是直接用机场，均支持 4K/8K 秒开：

* **【NodeMach】**：精品线路 VPS，CN2 GIA，含 IPv4 与 /64 IPv6。通过 Chris 专属链接购买与续费，终身额外享 **95 折**。
  [👆 点击前往专属优惠](https://www.nodemach.com/welcome?vcd=9f2694fe)
* **【极速cloud机场】：** 极速稳定的顶级优化线路，全节点解锁 ChatGPT 与流媒体。
  [👉 点击前往注册试用](https://191.101.132.80/#/register?code=yMetD7Ux)
* **【搬瓦工 BandwagonHost】：** 传家宝级高端 VPS，极其适合自建稳定不翻车的强力翻墙节点！
  [👉 点击这里直达抢购](https://bandwagonhost.com/aff.php?aff=82013)
* **各价位VPS推荐：** [点击查看](https://lanyun122.github.io/blog/recommend/1-vps/)



---

## 二、 🏠 纯净住宅 IP 与防封节点资源（跨境避坑神器）

做跨境电商、TikTok 运营或 Web3 多号防封，最核心的就是要有**纯净的美国/海外原生家庭宽带 IP**，别再使用公用廉价节点导致封号：

* **【Webshare】：** 全网极致性价比的静态住宅 IP，月付低至 4.8 元，深评测绝对不过期！
  [👉 点击领取优惠注册](https://www.webshare.io/?referral_code=lq6gy4n0ui6c)
* **【Talor 住宅代理】：** 高纯净度住宅代理平台，业务成功率极高。注册时填写博主邀请码 `as5pidqk` 享受专属福利。
  [👉 点击前往直达后台](https://dashboard.talordata.com/reg?inviter_code=as5pidqk)
* **【OnesProxy】**：静态 ISP 代理。通过推广链接注册可领取 **9 折**优惠券，注册时也可填写邀请码「u900002035」。
  [👆 点击领取优惠注册](https://app.onesproxy.com/channel_agent/track?invite_code=u900002035&user_source=1)


---


## 三、 📱 代理工具

- **Windows / macOS（Clash Verge Rev）：**[点击跳转](https://github.com/Clash-Verge-rev/clash-verge-rev/releases/latest)

- **v2rayN：** [GitHub Releases 下载最新版](https://github.com/2dust/v2rayN/releases/latest)

- **Android（NekoBox）：**[点击跳转](https://github.com/MatsuriDayo/NekoBoxForAndroid/releases)

- **iOS / macOS（Shadowrocket）：**[点击跳转](https://apps.apple.com/us/app/shadowrocket/id932747118)

###  3X-UI 一键部署命令

在 FinalShell 中复制并执行下面的命令：

固定安装 3X-UI v3.6.0（与本教程版本保持一致）
```bash
bash <(curl -Ls https://raw.githubusercontent.com/mhsanaei/3x-ui/master/install.sh) v3.6.0
```

### 🎬 链式代理配置教程

用静态住宅 IP 做前置代理时，可按下面两条视频配置链式代理。

**iOS（Shadowrocket / 小火箭）：** [点击观看教程](https://youtu.be/tQCkRt8d5NA)

**Windows / macOS（Clash Verge）：** [点击观看教程](https://youtu.be/UvU213ebRQE)

**Windows （v2rayN）：** [点击观看教程](https://youtu.be/LdflraxfvEs?si=YiAPw2ERJLLbP1iR)


---

## 四、 💳 国际支付方式

### 🌐 国际虚拟卡

- **Bybit U 卡申请教程：**

  [▶ Bybit U卡（台湾）](https://partner.bybit.com/b/148332)
  [▶ Bybit U卡（哈萨克斯坦）](https://partner.bybit.com/b/148332)

**Bybit 充值教程：** [点击观看教程](https://youtu.be/b0fhhFboCYw)

### 🏦 实体银行卡

- **招商银行万事达人民币普卡（实体借记卡）：**

  [▶ 前往招商银行官方渠道申请](https://market.cmbchina.com/MPage/online/240909170402139/wsdsjk/index.html)

  > 打开招商银行 App，搜索“万事达普卡”，按照页面提示提交申请。

### 美国地址生成器
- **美国地址格式参考工具：** [点击跳转](https://www.meiguodizhi.com/)

---

  
---

## 五、 🔍 IP 质量检测工具

- 👉 **[Ping0](https://ping0.cc/)（查询当前网络 IP 纯净度）**
- 👉 **[IPinfo](https://ipinfo.io/tools/pingable-ips)（查询当前网络 IP 类型以及ASN）**
- 👉 **[ip.net IP 检测](https://ip.net.coffee/)**
- 👉 **[ipok.io IP 检测](https://ipok.io/)**
- 👉 **[IPIPAI IP 检测](https://ipipai.com/index-zh.html)**


## 六、 🎬 奈飞 / Disney+ / AI 工具独立账号合租

买得起节点，但看不起几百块一年的流媒体官方会员？使用平台发车，花几块钱直接上车顶流 AI 和影音综合平台：

## 🏆 账号星球 (Chris节约时间推荐)

* **📝 平台简介：** 一个综合性的海外账号与数字服务交易平台。如果你不想在基础的注册环节浪费太多精力，这里可以作为你的“出海补给站”。
* **🛒 核心业务：** **TG (Telegram) 电报账号**
  * **ChatGPT / Gemini 等各类热门 AI 工具成品号及订阅代充**
  * 海外各区 Apple ID (美区/港区/日区等)
  * Google 账号、Gmail 邮箱、微软账号
  * 常见社媒成品账号 (Twitter/X、Facebook、Instagram 等)
* **💰 折扣福利：** 🎁 **点击下方链接直达平台后，记得先领取 5 元专属优惠券再下单！**
* **🔗 官方选购通道：** [👉 点击直达账号星球 (Chris专属推荐) ↗](https://accboy7chris.acceboy.com)

---


## 🚌 环球巴士 · 借个号（短期会员租赁推荐）

如果只是偶尔看一部剧、临时使用 AI 工具，单独购买 Netflix、YouTube、ChatGPT 等长期会员，不但价格高，很多时候账号还会闲置。

环球巴士的 **“借个号”** 业务主打按需短租：需要时再借，用完即停，不必为了几天的使用需求购买整月甚至整年的会员。

- **🎫 按需短租：** 追剧、写论文或临时使用某项工具时，可以根据商品选择短期租赁，减少长期订阅产生的闲置费用。
- **🧰 类型丰富：** 覆盖影视、音乐、AI 工具和设计软件等类别；官网目前展示 Netflix、YouTube、Spotify、ChatGPT、Adobe PS＋LR 等服务。
- **🔄 一个会员灵活切换：** 不需要分别订阅多个平台，可根据自己的需求借用不同账号。
- **👥 支持多个同时借用：** 白银、黄金和钻石会员分别支持同时借用 1 个、2 个和 3 个账号。
- **💰 入门成本较低：** 月付会员目前最低 ¥29.99 起，更适合使用频率不固定、但偶尔需要高价会员服务的用户。
- **💡 支持提交心愿：** 如果暂时没有想要的平台，可以提交产品名称，需求较高的服务可能优先采购上架。
- **🛡️ 提供售后规则：** 根据官方协议，首次租用后 24 小时内可以申请首单退款；充值、礼品卡和兑换码等特殊商品除外，具体条件请查看官方规则。

> 官网展示的账号种类和实际库存可能随时调整，购买前建议先确认租期、设备数量、地区限制和使用规则。共享账号不建议保存个人隐私、支付信息或重要文件。

- **🎁 专属优惠：** 下单时填写优惠码 `lanyun`，首单享 **9 折优惠**
- **🔗 官方邀请链接：** [点击进入环球巴士](https://universalbus.cn?s=fpoRdmZCPZ)

> **推广说明：** 本链接属于邀请推广链接，通过该链接购买可能会为本站带来一定推广收益，还会降低你的购买价格。请根据自己的实际需求理性选择。


---

## 七、 📱 跨境硬件与 eSIM 神器

做跨境运营、注册各类海外高风险账号（如 Telegram、美区 Apple ID、TikTok 等），海外手机卡是刚需！

这里为你推荐kitesim的两款神卡，两款神卡的核心属性对比：
## 💡 两款神卡核心属性对比

| 核心维度 | 🇭🇰 香港带号漫游流量卡（主推） | 🍁 KiteSim 加拿大保号卡 |
| :--- | :--- | :--- |
| **月租/价格** | **低至 $0.56 / GB**（0月租，长周期流量包） | **$0.1 美元 / 月**（几乎白嫖，网页直接接码） |
| **核心功能** | 国内免 VPN 翻墙、带有香港实体号码 | 海外短信接码、注册账号、长期保号 |
| **网络漫游** | 漫游直接绕过 GFW，开数据即上外网 | 适合在国内长期待机接短信 |
| **AI 解锁能力** | **直接解锁 ChatGPT、Gemini 等 AI** | 仅作为号码使用（不含大流量） |
| **最适合人群** | 经常出差旅游、厌倦梯子、重度 AI 依赖者 | 需要批量养号、绑定银行/交易所/APP 的用户 |
| **购买链接** | [立即抢购香港漫游卡](https://h5.kitesim.co/register/?invite=CSZHOC) | [立即申请加拿大神卡](https://h5.kitesim.co/register/?invite=CSZHOC)  |

---
* **【Xesim 写卡器】—— 终极黑科技，让你的普通国产手机秒变支持全球 eSIM 的手机！**
  * **博主专属连接：** [👉 点击前往官网查看与选购](https://xesim.cc/?DIST=RkdHGlk%3D)
  * **专属九折优惠码：** 结算时输入 `KX13bx` 即享全单 **9 折**优惠！

---

## 🔥 加入 Chris Talk 专属交流社区

> 💡 **搭建节点遇到疑难杂症？翻墙或者跨境防封碰到坑？**
> 欢迎直接点击加入我们的 Telegram 粉丝群，与各位大佬一起交流探讨！
> [👉 点击立即加入 Telegram 交流群](https://t.me/+BwyeTrhg9NQ5MjVl)

---

## 八、 🎁 {today_cn}免费节点限时领取区

!!! warning "节点有效提示"
    * 下方节点为单节点分享，不支持导入订阅，请点击“一键复制”后在客户端（v2rayN / 小火箭 / Clash / Mihomo）中选择 **“从剪贴板导入”**。
    * **今日专属密码**已经公布在今日的 YouTube 视频画面或置顶评论中！

<div id="lock-screen" style="margin-top: 25px; padding: 30px; background: linear-gradient(145deg, #181818, #222222); text-align: center; border-radius: 12px; border: 1px solid #333; box-shadow: 0 10px 30px rgba(0,0,0,0.5);">
  <div style="font-size: 3rem; margin-bottom: 10px;">🔒</div>
  <h3 style="color: #ffffff; margin-top: 0;">今日免费节点口令验证</h3>
  <p style="color: #aaa; margin-bottom: 20px; font-size: 0.9rem;">输入今日 YouTube 视频中的专属口令，即可查看经过自动预筛选的节点：</p>
  
  <div style="display: flex; justify-content: center; gap: 10px; max-width: 350px; margin: 0 auto;">
    <input type="password" id="node-pwd" placeholder="请输入今日视频密码" style="flex: 1; padding: 12px 16px; border-radius: 6px; border: 1px solid #555; background: #000; color: #fff; font-size: 1rem; text-align: center; outline: none;">
    <button onclick="checkPwd()" style="padding: 12px 20px; background-color: #00c853; color: #fff; border: none; border-radius: 6px; cursor: pointer; font-weight: bold; font-size: 1rem; transition: background 0.2s;">解锁 ⚡</button>
  </div>
  <p id="error-msg" style="color: #ff5252; font-size: 0.85rem; margin-top: 15px; display: none;">❌ 密码错误，请前往今日 YouTube 视频获取正确密码！</p>
</div>

<div id="secret-nodes" style="display:none; margin-top: 25px; padding: 25px; background: #111111; border-top: 4px solid #00c853; border-radius: 8px; box-shadow: 0 5px 20px rgba(0,0,0,0.3);">
  <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 15px; flex-wrap: wrap; gap: 10px;">
    <h3 style="color: #00c853; margin: 0;">🎉 解锁成功！请在 24 小时内导入使用：</h3>
    <button onclick="copyAllNodes()" id="copy-btn" style="padding: 8px 16px; background: #24A1DE; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-weight: bold; font-size: 0.85rem;">📋 一键复制全部节点</button>
  </div>
  
  <p style="color: #888; font-size: 0.8rem; margin-bottom: 10px;">💡 操作提示：点击上方蓝色按钮复制全部内容，然后打开客户端按 <kbd>Ctrl</kbd> + <kbd>V</kbd>（手机端点击从剪贴板添加）即可！</p>

  <textarea id="node-list" readonly style="width: 100%; height: 280px; background: #000000; color: #00e676; padding: 15px; border-radius: 6px; border: 1px solid #333; font-family: monospace; font-size: 0.85rem; line-height: 1.5; resize: vertical; outline: none;">{nodes_html}</textarea>
</div>

<script>
function checkPwd() {{
  var inputPwd = document.getElementById('node-pwd').value.trim();
  var correctPwd = {password_js};
  
  if(inputPwd === correctPwd) {{
    document.getElementById('secret-nodes').style.display = 'block';
    document.getElementById('lock-screen').style.display = 'none';
  }} else {{
    var errorMsg = document.getElementById('error-msg');
    errorMsg.style.display = 'block';
    document.getElementById('node-pwd').style.borderColor = '#ff5252';
    setTimeout(function(){{ errorMsg.style.display = 'none'; document.getElementById('node-pwd').style.borderColor = '#555'; }}, 3000);
  }}
}}

document.getElementById('node-pwd').addEventListener('keypress', function (e) {{
    if (e.key === 'Enter') {{ checkPwd(); }}
}});

function copyAllNodes() {{
  var nodeText = document.getElementById('node-list');
  nodeText.select();
  nodeText.setSelectionRange(0, 99999);
  navigator.clipboard.writeText(nodeText.value).then(function() {{
    var btn = document.getElementById('copy-btn');
    var originalText = btn.innerHTML;
    btn.innerHTML = '✅ 复制成功！快去导入吧';
    btn.style.backgroundColor = '#00c853';
    setTimeout(function() {{
      btn.innerHTML = originalText;
      btn.style.backgroundColor = '#24A1DE';
    }}, 2500);
  }});
}}
</script>
"""
    
    return md_content


def generate_markdown():
    post_date = datetime.now().date()
    today_str = post_date.isoformat()
    password = str(get_today_password(today_str))
    md_content = _render_markdown(post_date, password, fetch_and_clean_nodes())
    os.makedirs(POSTS_DIR, exist_ok=True)
    file_path = os.path.join(POSTS_DIR, f"{today_str}.md")
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(md_content)
    print(f"✅ 成功生成今日文章: {file_path}")
    print(f"🔑 今日专属解密密码已设定为: 【 {password} 】")

# The hosted workflow still calls the original no-argument entry point.
# Local checks build their own core profile from public subscriptions.
LOCAL_NODE_SOURCES = (
    ("ProxyRift Light", "json", "https://raw.githubusercontent.com/rekt0ro/ProxyRift/main/subscriptions/light-singbox.json"),
    ("Ruk1ng freeSub", "json", "https://raw.githubusercontent.com/Ruk1ng001/freeSub/main/singBox.json"),
    ("ClashFree", "clash", "https://clashfree.cc/sub/clash.yaml"),
)
CLASHSUBURL_PATTERN = "https://nodesub.clashsuburl.com/{date:%Y/%m}/clashsuburl-{date:%Y%m%d}.yaml"
LOCAL_BEIJING_TIME = timezone(timedelta(hours=8))
LOCAL_CONNECT_WORKERS = 16
LOCAL_MIN_DOWNLOAD_MBPS = 3.0
LOCAL_SAMPLE_SECONDS = 6.0
LOCAL_SAMPLE_BYTES = 4_000_000
LOCAL_STREAMS = 3
LOCAL_TIMEOUT_SECONDS = 5.0
LOCAL_RECHECK_GAP_SECONDS = 45.0
LOCAL_BATCH_SIZE = 24
LOCAL_TARGETS = (
    ("OVH UK", "lon1-eri.speedtest.network.ovh.net", "/files/100Mb.dat"),
    ("OVH France", "lil1-rbx.speedtest.network.ovh.net", "/files/100Mb.dat"),
    ("Vultr Tokyo", "hnd-jp-ping.vultr.com", "/vultr.com.100MB.bin"),
)
LOCAL_PROTOCOL_FIELDS = {
    "hysteria2": {"password", "obfs", "up_mbps", "down_mbps"},
    "shadowsocks": {"method", "password"},
    "vless": {"uuid", "flow", "packet_encoding", "transport"},
    "vmess": {"uuid", "security", "alter_id", "packet_encoding", "transport"},
    "trojan": {"password", "transport"},
    "tuic": {"uuid", "password", "congestion_control", "udp_relay_mode", "zero_rtt_handshake"},
}
LOCAL_TLS_FIELDS = {
    "enabled", "server_name", "insecure", "alpn", "min_version", "max_version",
    "utls", "reality", "certificate_public_key_sha256",
}
LOCAL_TRANSPORT_FIELDS = {
    "ws": {"type", "path", "headers", "max_early_data", "early_data_header_name"},
    "grpc": {"type", "service_name", "idle_timeout", "ping_timeout", "permit_without_stream"},
    "http": {"type", "host", "path", "method", "headers", "idle_timeout", "ping_timeout"},
    "httpupgrade": {"type", "host", "path", "headers"},
    "quic": {"type"},
}


@dataclass
class LocalNode:
    name: str
    outbound: dict
    source: str = ""


def _local_node(raw):
    """Build one outbound from a public profile without importing its runtime settings."""
    common = {"type", "tag", "server", "server_port", "tls", "network"}
    if not isinstance(raw, dict) or not isinstance(raw.get("type"), str):
        return None
    fields = LOCAL_PROTOCOL_FIELDS.get(raw["type"])
    if fields is None or raw.keys() - (common | fields):
        return None
    host = raw.get("server")
    port = raw.get("server_port")
    if not isinstance(host, str) or not _valid_public_host(host):
        return None
    if type(port) is not int or not 1 <= port <= 65535:
        return None

    tls = raw.get("tls", {})
    if not isinstance(tls, dict) or tls.keys() - LOCAL_TLS_FIELDS:
        return None
    if tls.get("insecure", False) is not False:
        return None
    for key, allowed in (
        ("utls", {"enabled", "fingerprint"}),
        ("reality", {"enabled", "public_key", "short_id"}),
    ):
        value = tls.get(key, {})
        if not isinstance(value, dict) or value.keys() - allowed:
            return None

    if "transport" in raw:
        transport = raw["transport"]
        if not isinstance(transport, dict) or not isinstance(transport.get("type"), str):
            return None
        allowed = LOCAL_TRANSPORT_FIELDS.get(transport["type"])
        if allowed is None or transport.keys() - allowed:
            return None

    if "obfs" in raw:
        obfs = raw["obfs"]
        if not isinstance(obfs, dict) or obfs.keys() - {"type", "password"}:
            return None

    try:
        addresses = [
            entry[-1] for entry in _resolve_public_endpoints(host, port)
            if not ipaddress.ip_address(entry[-1]).is_multicast
        ]
    except (OSError, ValueError):
        return None
    if not addresses:
        return None

    outbound = {key: value for key, value in raw.items() if key != "tag"}
    outbound["server"] = next((ip for ip in addresses if ":" not in ip), addresses[0])
    if tls.get("enabled"):
        outbound["tls"] = {**tls, "server_name": tls.get("server_name") or host}
    name = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", str(raw.get("tag") or raw["type"]))[:100]
    if "://" in name:
        name = raw["type"]
    return LocalNode(name, outbound)


def _local_clash_outbound(proxy):
    """Translate the connection fields used by the public Clash feeds."""
    if not isinstance(proxy, dict) or not isinstance(proxy.get("type"), str):
        return None
    protocol = proxy["type"].lower()
    common = {"name", "type", "server", "port", "udp"}
    security = {"tls", "sni", "servername", "alpn", "client-fingerprint", "skip-cert-verify"}
    transport = {"network", "ws-opts", "grpc-opts"}
    fields = {
        "ss": {"cipher", "password"},
        "vmess": {"uuid", "cipher", "alterId", "packet-encoding"} | security | transport,
        "vless": {"uuid", "flow", "packet-encoding", "reality-opts"} | security | transport,
        "trojan": {"password"} | security | transport,
        "hysteria2": {"password", "auth", "obfs", "obfs-password"} | security,
    }.get(protocol)
    if fields is None or proxy.keys() - (common | fields):
        return None
    if proxy.get("skip-cert-verify", False) is not False:
        return None

    outbound = {
        "type": "shadowsocks" if protocol == "ss" else protocol,
        "tag": proxy.get("name") if isinstance(proxy.get("name"), str) else protocol,
        "server": proxy.get("server"),
        "server_port": proxy.get("port"),
    }
    if protocol in {"ss", "trojan", "hysteria2"}:
        password = proxy.get("password", proxy.get("auth"))
        if not isinstance(password, str) or not password:
            return None
        outbound["password"] = password
    if protocol == "ss":
        cipher = proxy.get("cipher")
        if not isinstance(cipher, str) or not cipher or cipher.lower() in LEGACY_SS_CIPHERS:
            return None
        outbound["method"] = cipher
        return outbound
    if protocol in {"vmess", "vless"}:
        user_id = proxy.get("uuid")
        if not isinstance(user_id, str):
            return None
        try:
            uuid.UUID(user_id)
        except ValueError:
            return None
        outbound["uuid"] = user_id
        if "packet-encoding" in proxy:
            outbound["packet_encoding"] = proxy["packet-encoding"]
        if protocol == "vmess":
            outbound["security"] = proxy.get("cipher", "auto")
            try:
                outbound["alter_id"] = int(proxy.get("alterId", 0))
            except (TypeError, ValueError, OverflowError):
                return None
        elif proxy.get("flow"):
            outbound["flow"] = proxy["flow"]
    if protocol == "hysteria2" and proxy.get("obfs"):
        if not isinstance(proxy.get("obfs-password"), str):
            return None
        outbound["obfs"] = {"type": proxy["obfs"], "password": proxy["obfs-password"]}

    network = proxy.get("network") or "tcp"
    if not isinstance(network, str):
        return None
    if network == "ws":
        options = proxy.get("ws-opts", {})
        if not isinstance(options, dict) or options.keys() - {
            "path", "headers", "max-early-data", "early-data-header-name",
        } or "grpc-opts" in proxy:
            return None
        outbound["transport"] = {
            "type": "ws",
            "path": options.get("path") or "/",
            **{key.replace("-", "_"): value for key, value in options.items() if key != "path"},
        }
    elif network == "grpc":
        options = proxy.get("grpc-opts", {})
        if not isinstance(options, dict) or options.keys() - {"grpc-service-name"} or "ws-opts" in proxy:
            return None
        outbound["transport"] = {"type": "grpc", "service_name": options.get("grpc-service-name", "")}
    elif network not in {"tcp", "raw"} or proxy.keys() & {"ws-opts", "grpc-opts"}:
        return None

    reality = proxy.get("reality-opts")
    if proxy.get("tls") is True or protocol in {"trojan", "hysteria2"} or reality is not None:
        tls = {"enabled": True, "server_name": proxy.get("servername") or proxy.get("sni") or proxy.get("server")}
        if proxy.get("alpn"):
            tls["alpn"] = proxy["alpn"]
        if proxy.get("client-fingerprint") or reality is not None:
            fingerprint = proxy.get("client-fingerprint") or "chrome"
            if not isinstance(fingerprint, str) or fingerprint not in {
                "chrome", "firefox", "edge", "safari", "360", "qq", "ios", "android", "random", "randomized",
            }:
                return None
            tls["utls"] = {"enabled": True, "fingerprint": fingerprint}
        if reality is not None:
            if not isinstance(reality, dict) or reality.keys() - {"public-key", "short-id"}:
                return None
            public_key = reality.get("public-key")
            short_id = reality.get("short-id", "")
            if not isinstance(public_key, str) or not public_key or not isinstance(short_id, str):
                return None
            tls["reality"] = {"enabled": True, "public_key": public_key, "short_id": short_id}
        outbound["tls"] = tls
    elif proxy.get("tls", False) is not False:
        return None
    return outbound



LOCAL_SHARE_SS_METHODS = {
    "aes-128-gcm", "aes-256-gcm", "chacha20-ietf-poly1305", "xchacha20-ietf-poly1305",
    "2022-blake3-aes-128-gcm", "2022-blake3-aes-256-gcm", "2022-blake3-chacha20-poly1305",
}
LOCAL_SHARE_FINGERPRINTS = {
    "chrome", "firefox", "edge", "safari", "360", "qq", "ios", "android", "random", "randomized",
}


def _share_query_text(value):
    """Reject values that older v2rayN releases would unescape or trim a second time."""
    return (
        isinstance(value, str)
        and value == value.strip()
        and urllib.parse.unquote(value) == value
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    )


def _local_tls_query(tls, protocol):
    if not tls.get("enabled"):
        return {"security": "none"} if protocol == "vless" else None
    if tls.get("insecure") or any(
        tls.get(key) for key in ("min_version", "max_version", "certificate_public_key_sha256")
    ):
        return None
    server_name = tls.get("server_name")
    if not _share_query_text(server_name) or not server_name:
        return None

    query = {"sni": server_name, "insecure": "0"}
    alpn = tls.get("alpn")
    if alpn:
        if not isinstance(alpn, list) or any(not _share_query_text(item) or not item or "," in item for item in alpn):
            return None
        query["alpn"] = ",".join(alpn)

    utls = tls.get("utls", {})
    reality = tls.get("reality", {})
    if protocol == "hysteria2":
        return None if utls.get("enabled") or reality.get("enabled") else query

    query["security"] = "tls"
    if utls.get("enabled"):
        fingerprint = utls.get("fingerprint") or "chrome"
        if not isinstance(fingerprint, str) or fingerprint not in LOCAL_SHARE_FINGERPRINTS:
            return None
        query["fp"] = fingerprint
    if reality.get("enabled"):
        public_key = reality.get("public_key")
        short_id = reality.get("short_id", "")
        if "fp" not in query or not _share_query_text(public_key) or not public_key or not _share_query_text(short_id):
            return None
        query.update(security="reality", pbk=public_key, sid=short_id)
    return query


def _local_transport_query(transport):
    kind = transport.get("type")
    if kind is None:
        return {"type": "tcp"}
    if kind == "ws":
        if transport.get("max_early_data") or transport.get("early_data_header_name"):
            return None
        headers = transport.get("headers", {})
        path = transport.get("path") or "/"
        if not _share_query_text(path) or not path.startswith("/") or re.search(r"[?&](?:ed|eh)=", path):
            return None
        if not isinstance(headers, dict) or any(not isinstance(k, str) or k.lower() != "host" for k in headers):
            return None
        if len(headers) > 1:
            return None
        host = next(iter(headers.values()), "")
        if isinstance(host, list) and len(host) == 1:
            host = host[0]
        if not _share_query_text(host):
            return None
        return {"type": "ws", "path": path, **({"host": host} if host else {})}
    if kind == "grpc" and not any(transport.get(k) for k in ("idle_timeout", "ping_timeout", "permit_without_stream")):
        service_name = transport.get("service_name", "")
        if _share_query_text(service_name):
            return {"type": "grpc", "serviceName": service_name}
    return None


def _local_share_uri(node):
    """Serialize only outbounds whose measured settings survive clipboard import."""
    outbound = node.outbound
    protocol = outbound["type"]
    if outbound.get("network"):
        return None

    endpoint = f"{_format_host(outbound['server'])}:{outbound['server_port']}"
    label = urllib.parse.quote(node.name, safe="")
    if protocol == "shadowsocks":
        method = outbound.get("method")
        password = outbound.get("password")
        if (
            not isinstance(method, str)
            or method not in LOCAL_SHARE_SS_METHODS
            or not isinstance(password, str)
            or not password
            or outbound.get("tls")
        ):
            return None
        if method.startswith("2022-"):
            userinfo = f"{urllib.parse.quote(method, safe='')}:{urllib.parse.quote(password, safe='')}"
        else:
            userinfo = base64.urlsafe_b64encode(f"{method}:{password}".encode()).decode().rstrip("=")
        return f"ss://{userinfo}@{endpoint}#{label}"

    if protocol not in {"vless", "trojan", "hysteria2"}:
        return None
    query = _local_tls_query(outbound.get("tls", {}), protocol)
    if query is None:
        return None
    if protocol == "hysteria2":
        if outbound.get("up_mbps") or outbound.get("down_mbps"):
            return None
        auth = outbound.get("password")
        obfs = outbound.get("obfs")
        if obfs:
            password = obfs.get("password")
            if obfs.get("type") != "salamander" or not _share_query_text(password) or not password:
                return None
            query.update(obfs="salamander", **{"obfs-password": password})
    else:
        transport = _local_transport_query(outbound.get("transport", {}))
        if transport is None:
            return None
        query.update(transport)
        auth = outbound.get("password")
        if protocol == "vless":
            if outbound.get("packet_encoding") not in (None, "", "xudp"):
                return None
            auth = outbound.get("uuid")
            try:
                uuid.UUID(auth)
            except (TypeError, ValueError, AttributeError):
                return None
            query["encryption"] = "none"
            flow = outbound.get("flow")
            if flow:
                if flow not in ("xtls-rprx-vision", "xtls-rprx-vision-udp443"):
                    return None
                query["flow"] = flow

    if not _share_query_text(auth) or not auth:
        return None
    userinfo = urllib.parse.quote(auth, safe="")
    params = urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
    return f"{protocol}://{userinfo}@{endpoint}?{params}#{label}"


def _local_source_specs(today=None):
    if today is None:
        today = datetime.now(LOCAL_BEIJING_TIME).date()
    fixed = tuple((label, kind, (url,)) for label, kind, url in LOCAL_NODE_SOURCES)
    daily_urls = tuple(CLASHSUBURL_PATTERN.format(date=today - timedelta(days=days)) for days in (0, 1))
    return fixed + (("Clashsuburl", "clash", daily_urls),)


def _fetch_local_source(indexed_source):
    index, source = indexed_source
    label, kind, urls = source
    if kind == "clash" and yaml is None:
        return label, kind, [], None, "当前 Python 缺少 PyYAML"
    for url in urls:
        result = fetch_from_url(index, url)
        if not result.content:
            continue
        if kind == "json":
            try:
                profile = json.loads(result.content)
            except ValueError:
                continue
        else:
            try:
                profile = yaml.safe_load(result.content)
            except yaml.YAMLError:
                continue
        key = "outbounds" if kind == "json" else "proxies"
        entries = profile.get(key) if isinstance(profile, dict) else None
        if isinstance(entries, list) and entries:
            return label, kind, entries, url, None
    return label, kind, [], None, "订阅读取失败、格式错误或列表为空"


def _load_local_nodes(today=None):
    sources = _local_source_specs(today)
    groups = []
    source_total = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=FETCH_WORKERS) as executor:
        fetched = list(executor.map(_fetch_local_source, enumerate(sources)))
        for label, kind, entries, url, error in fetched:
            if error:
                print(f"  {label}：{error}", flush=True)
                continue
            source_total += len(entries)
            candidates = entries[:MAX_NODES_PER_SOURCE]
            if kind == "clash":
                candidates = [_local_clash_outbound(entry) for entry in candidates]
            batch = [node for node in executor.map(_local_node, candidates) if node]
            for node in batch:
                node.source = label
            if label == "ProxyRift Light":
                batch.sort(key=lambda node: node.outbound["type"] != "hysteria2")
            suffix = f"（{url.rsplit('/', 1)[-1]}）" if label == "Clashsuburl" else ""
            print(f"  {label}{suffix}：订阅 {len(entries)} 条，支持且可解析 {len(batch)} 条", flush=True)
            groups.append(batch)
    if not source_total:
        raise RuntimeError("本机未能读取任何订阅来源")

    # Interleave sources before applying the global cap so large feeds cannot fill the queue.
    distinct = {}
    for group in zip_longest(*groups):
        for node in group:
            if node is None:
                continue
            try:
                key = json.dumps(node.outbound, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError, RecursionError):
                continue
            distinct.setdefault(key, node)
            if len(distinct) >= MAX_PROBE_CANDIDATES:
                return list(distinct.values()), source_total
    return list(distinct.values()), source_total

def _local_core_config(nodes, ports):
    inbounds = []
    outbounds = []
    rules = []
    for index, (node, port) in enumerate(zip(nodes, ports)):
        inbound_tag = f"check-in-{index}"
        outbound_tag = f"check-node-{index}"
        inbounds.append({"type": "http", "tag": inbound_tag, "listen": "127.0.0.1", "listen_port": port})
        outbounds.append({**node.outbound, "tag": outbound_tag})
        rules.append({"inbound": [inbound_tag], "action": "route", "outbound": outbound_tag})
    rules.append({"action": "reject"})
    return {
        "log": {"disabled": True},
        "inbounds": inbounds,
        "outbounds": outbounds,
        "route": {"rules": rules},
    }


@contextlib.contextmanager
def _start_local_core(executable, nodes):
    """Launch a temporary loopback proxy, with its configuration supplied over stdin."""
    with contextlib.ExitStack() as stack:
        sockets = []
        for _ in nodes:
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            sockets.append(listener)
        ports = [listener.getsockname()[1] for listener in sockets]
        payload = json.dumps(_local_core_config(nodes, ports)).encode("utf-8")

    with subprocess.Popen(
        [executable, "run", "-c", "stdin"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    ) as process:
        try:
            try:
                process.stdin.write(payload)
                process.stdin.close()
            except OSError as exc:
                raise RuntimeError("sing-box 未能载入测速配置") from exc

            deadline = time.monotonic() + LOCAL_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"sing-box 启动失败（退出码 {process.returncode}）")
                try:
                    with socket.create_connection(("127.0.0.1", ports[0]), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                raise RuntimeError("sing-box 本机测速端口启动超时")
            yield ports
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def _local_range_response(port, target, offset, size, context):
    _, host, path = target
    client = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=LOCAL_TIMEOUT_SECONDS)
    client.set_tunnel(host, 443)
    end = offset + size - 1
    try:
        client.request("GET", path, headers={
            "Host": host,
            "Range": f"bytes={offset}-{end}",
            "Accept-Encoding": "identity",
            "Connection": "close",
        })
        response = client.getresponse()
        if response.status != 206 or not response.getheader("Content-Range", "").startswith(f"bytes {offset}-{end}/"):
            raise ConnectionError(f"测速端点返回 HTTP {response.status} 或范围不符")
        if response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise ConnectionError("测速端点返回了压缩内容")
        return client, response
    except BaseException:
        client.close()
        raise


def _local_probe_target(port, context):
    for target in LOCAL_TARGETS:
        try:
            client, response = _local_range_response(port, target, 0, 4096, context)
            with contextlib.closing(client), contextlib.closing(response):
                if len(response.read(4096)) == 4096:
                    return target
        except (OSError, http.client.HTTPException):
            continue
    return None


def _local_download_round(port, target, context, sample_offset):
    started = []
    ready = threading.Barrier(
        LOCAL_STREAMS,
        action=lambda: started.append(time.perf_counter()),
        timeout=LOCAL_TIMEOUT_SECONDS,
    )

    def sample(stream_index):
        offset = sample_offset + stream_index * LOCAL_SAMPLE_BYTES
        try:
            client, response = _local_range_response(port, target, offset, LOCAL_SAMPLE_BYTES, context)
            with contextlib.closing(client), contextlib.closing(response):
                ready.wait()
                deadline = started[0] + LOCAL_SAMPLE_SECONDS
                received = 0
                while received < LOCAL_SAMPLE_BYTES and time.perf_counter() < deadline:
                    try:
                        chunk = response.read1(min(65536, LOCAL_SAMPLE_BYTES - received))
                    except TimeoutError:
                        if time.perf_counter() < deadline:
                            raise
                        break
                    if time.perf_counter() >= deadline:
                        break
                    if not chunk:
                        raise ConnectionError("测速数据提前结束")
                    received += len(chunk)
                return received, min(time.perf_counter(), deadline)
        except (OSError, http.client.HTTPException, threading.BrokenBarrierError):
            ready.abort()
            raise

    with concurrent.futures.ThreadPoolExecutor(max_workers=LOCAL_STREAMS) as executor:
        results = list(executor.map(sample, range(LOCAL_STREAMS)))
    total = sum(byte_count for byte_count, _ in results)
    elapsed = max(finished for _, finished in results) - started[0]
    return total * 8 / (elapsed * 1_000_000) if elapsed > 0 else 0.0


def _check_local_batch(executable, nodes, context, passed):
    first_round_passes = []
    with _start_local_core(executable, nodes) as ports:
        with concurrent.futures.ThreadPoolExecutor(max_workers=LOCAL_CONNECT_WORKERS) as executor:
            reachable = list(executor.map(lambda port: _local_probe_target(port, context), ports))
        print(f"  连通性初筛通过 {sum(target is not None for target in reachable)}/{len(nodes)} 条", flush=True)

        for node, port, preferred_target in zip(nodes, ports, reachable):
            if preferred_target is None:
                continue
            endpoint = (node.outbound["server"], node.outbound["server_port"])
            if endpoint in passed:
                continue
            targets = (preferred_target,) + tuple(target for target in LOCAL_TARGETS if target != preferred_target)
            for target in targets:
                try:
                    speed = _local_download_round(port, target, context, LOCAL_SAMPLE_BYTES * LOCAL_STREAMS)
                except (OSError, http.client.HTTPException, threading.BrokenBarrierError):
                    continue
                if speed >= LOCAL_MIN_DOWNLOAD_MBPS:
                    first_round_passes.append((node, endpoint, port, target, speed, time.monotonic()))
                    break
            else:
                print(f"  {node.name}：首轮未达到门槛或未完成测速", flush=True)

        for node, endpoint, port, target, first_speed, finished_at in first_round_passes:
            if endpoint in passed:
                continue
            time.sleep(max(0.0, finished_at + LOCAL_RECHECK_GAP_SECONDS - time.monotonic()))
            try:
                second_speed = _local_download_round(port, target, context, 2 * LOCAL_SAMPLE_BYTES * LOCAL_STREAMS)
            except (OSError, http.client.HTTPException, threading.BrokenBarrierError):
                print(f"  {node.name}：{target[0]} 首轮 {first_speed:.2f} Mbps，复测失败", flush=True)
                continue
            passed_both = second_speed >= LOCAL_MIN_DOWNLOAD_MBPS
            status = "达标" if passed_both else "复测未达标"
            print(f"  {node.name}：{target[0]} {first_speed:.2f} / {second_speed:.2f} Mbps（{status}）", flush=True)
            if passed_both:
                passed[endpoint] = (node, first_speed, second_speed, target[0])


def _select_local_nodes(executable, post_date=None, *, shareable_only=False):
    if not executable or not os.path.isfile(executable):
        raise RuntimeError("找不到 sing-box，请通过 --sing-box 指定 sing-box.exe 的完整路径")
    executable = os.path.abspath(executable)
    try:
        nodes, source_count = _load_local_nodes(post_date)
    except OSError as exc:
        raise RuntimeError("读取订阅或解析公网节点地址失败") from exc
    print(f"本机测速：各源共读取 {source_count} 条，合并后候选 {len(nodes)} 条", flush=True)
    if shareable_only:
        nodes = [node for node in nodes if _local_share_uri(node) is not None]
        print(f"其中 {len(nodes)} 条配置可以生成客户端分享链接", flush=True)
    print(f"两轮下载均须达到 {LOCAL_MIN_DOWNLOAD_MBPS:g} Mbps，至少 {MIN_VERIFIED_NODES} 条，最多显示 {MAX_NODES} 条", flush=True)

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    passed = {}
    for start in range(0, len(nodes), LOCAL_BATCH_SIZE):
        batch = nodes[start:start + LOCAL_BATCH_SIZE]
        print(f"第 {start // LOCAL_BATCH_SIZE + 1} 批：测试 {len(batch)} 条", flush=True)
        try:
            _check_local_batch(executable, batch, context, passed)
        except RuntimeError as exc:
            print(f"  批量配置未能启动，改为逐条测试：{exc}", flush=True)
            for node in batch:
                try:
                    _check_local_batch(executable, [node], context, passed)
                except RuntimeError:
                    print(f"  {node.name}：当前 sing-box 无法运行此配置", flush=True)
        if len(passed) >= MAX_NODES:
            break

    selected = sorted(passed.values(), key=lambda item: (-min(item[1:3]), item[0].name))[:MAX_NODES]
    print(f"本机测速结束，{len(passed)} 条不同连接端点达标", flush=True)
    for index, (node, first, second, target_name) in enumerate(selected, start=1):
        print(f"  {index:02d}. {node.name} [{node.source} / {node.outbound['type']}] "
              f"{first:.2f} / {second:.2f} Mbps，{target_name}")

    return selected


def check_local_nodes(executable):
    selected = _select_local_nodes(executable)
    if len(selected) < MIN_VERIFIED_NODES:
        print(f"达标数量不足 {MIN_VERIFIED_NODES} 条")
        return 1
    return 0


def _write_new_local_post(path, markdown):
    """Commit the completed article without replacing an existing day's file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp", delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(markdown)
            temporary.flush()
            os.fsync(temporary.fileno())
        try:
            if os.name == "nt":
                temporary_path.rename(path)
            else:
                os.link(temporary_path, path)
        except FileExistsError:
            return False
        return True
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _resolve_blog_root(blog_root=None):
    if blog_root is None:
        script = Path(__file__).resolve()
        if script.parent.name != "scripts":
            raise RuntimeError("请通过 --repo-root 指定博客仓库目录")
        blog_root = script.parent.parent
    root = Path(blog_root).resolve()
    if not (root / "mkdocs.yml").is_file():
        raise RuntimeError("博客仓库目录应包含 mkdocs.yml")
    return root


def _daily_post_path(blog_root, post_date):
    return blog_root / POSTS_DIR / f"{post_date.isoformat()}.md"


def _is_local_daily_post(path, post_date):
    if not path.is_file() or path.is_symlink():
        return False
    with path.open(encoding="utf-8") as handle:
        return _local_post_marker(post_date) in handle.read(512).splitlines()


def generate_local_post(executable, *, blog_root=None, post_date=None, dry_run=False):
    root = _resolve_blog_root(blog_root)
    if post_date is None:
        post_date = datetime.now(LOCAL_BEIJING_TIME).date()
    path = _daily_post_path(root, post_date)
    if not dry_run and (path.exists() or path.is_symlink()):
        print(f"当天文章已存在，跳过：{path}")
        return 0

    selected = _select_local_nodes(executable, post_date, shareable_only=True)
    if len(selected) < MIN_VERIFIED_NODES:
        print(f"可分享且达标的节点不足 {MIN_VERIFIED_NODES} 个，跳过当天文章")
        return 1

    links = "\n".join(_local_share_uri(node) for node, *_ in selected)
    password = str(get_today_password(post_date.isoformat(), root / PASSWORD_FILE))
    markdown = _render_markdown(post_date, password, links, local_tested=True)
    if dry_run:
        print(f"试运行通过：{len(selected)} 个节点，文章目标 {path}")
    elif _write_new_local_post(path, markdown):
        print(f"已生成当天文章（{len(selected)} 个节点）：{path}")
    else:
        print(f"当天文章已存在，保留现有文件：{path}")
    return 0



def _run_publish_git(blog_root, *arguments):
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never"}
    try:
        result = subprocess.run(
            [
                "git", "-c", "user.name=ChrisTalk Blog Automation",
                "-c", "user.email=actions@github.com", "-C", str(blog_root), *arguments,
            ],
            env=environment, capture_output=True, encoding="utf-8", errors="replace", timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Git {arguments[0]} 超时") from exc
    except FileNotFoundError as exc:
        raise RuntimeError("找不到 Git，请在闲置电脑上确认 git --version") from exc
    if result.returncode:
        raise RuntimeError(f"Git {arguments[0]} 失败（退出码 {result.returncode}）")
    return result.stdout


@contextlib.contextmanager
def _local_publish_lock(blog_root):
    git_directory = blog_root / ".git"
    if not git_directory.is_dir():
        raise RuntimeError("自动发布需要使用闲置电脑上的独立 Git 克隆目录")
    with (git_directory / "daily-node-publish.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("已有一个本机发文任务在运行") from exc
        yield


def _publish_commit_parent(git, commit, article, subject):
    parents = git("rev-list", "--parents", "-n", "1", commit).split()
    changes = git("diff-tree", "--no-commit-id", "--name-status", "-r", commit).splitlines()
    if len(parents) != 2 or changes != [f"A\t{article}"] or git("show", "-s", "--format=%s", commit).strip() != subject:
        raise RuntimeError("本地发布分支包含额外改动，请先检查仓库")
    return parents[1]


def _publish_local_post(executable, blog_root, post_date):
    article_path = _daily_post_path(blog_root, post_date)
    article = article_path.relative_to(blog_root).as_posix()
    branch = f"node-publish/{post_date.isoformat()}"
    ref = f"refs/heads/{branch}"
    subject = f"每日免费节点 {post_date.isoformat()} [本机测速]"

    def git(*arguments):
        return _run_publish_git(blog_root, *arguments)

    git("fetch", "--no-tags", "origin", "main")
    remote = git("rev-parse", "FETCH_HEAD").strip()
    if git("ls-tree", remote, "--", article):
        print("GitHub 已有当天文章，跳过发布")
        return 0

    status = git("status", "--porcelain=v1", "-z", "--untracked-files=all")
    recover_article = status in (f"?? {article}\0", f"A  {article}\0")
    if status and not (
        recover_article and git("branch", "--show-current").strip() == branch
        and _is_local_daily_post(article_path, post_date)
    ):
        raise RuntimeError("发布仓库有其他未提交改动，请先检查仓库")

    if not recover_article:
        if ref in git("for-each-ref", "--format=%(refname)", ref).splitlines():
            git("switch", branch)
        else:
            git("switch", "-c", branch, remote)

    commits = git("rev-list", "--max-count=2", f"{remote}..HEAD").splitlines()
    if len(commits) > 1 or (commits and recover_article):
        raise RuntimeError("本地发布分支包含额外提交，请先检查仓库")

    if not commits:
        if not recover_article:
            git("merge", "--ff-only", remote)
            if generate_local_post(executable, blog_root=blog_root, post_date=post_date):
                return 0
        if not _is_local_daily_post(article_path, post_date):
            raise RuntimeError("找不到本机测速生成的当天文章")
        git("add", "--", article)
        git("commit", "-m", subject, "--only", "--", article)
        commits = [git("rev-parse", "HEAD").strip()]

    commit = commits[0]
    parent = _publish_commit_parent(git, commit, article, subject)
    if parent != remote:
        try:
            git("rebase", "--onto", remote, parent, branch)
        except RuntimeError:
            git("rebase", "--abort")
            raise
        commit = git("rev-parse", "HEAD").strip()
        if _publish_commit_parent(git, commit, article, subject) != remote:
            raise RuntimeError("本地发布提交与 GitHub 的 main 分支不同步")

    git("push", "origin", f"{commit}:refs/heads/main")
    print(f"已推送当天文章：{article}")
    return 0


def publish_local_post(executable, *, blog_root=None):
    blog_root = _resolve_blog_root(blog_root)
    post_date = datetime.now(LOCAL_BEIJING_TIME).date()
    with _local_publish_lock(blog_root):
        return _publish_local_post(executable, blog_root, post_date)


def main(argv=None):
    parser = argparse.ArgumentParser(description="每日免费节点文章生成及本机测速")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-only", action="store_true", help="只测速并在终端显示结果")
    mode.add_argument("--generate-local", action="store_true", help="使用本机测速达标节点生成当天文章")
    mode.add_argument("--publish-local", action="store_true", help="生成当天文章并只推送该文章到 GitHub")
    parser.add_argument("--repo-root", help="闲置电脑上独立博客仓库的完整路径")
    parser.add_argument("--dry-run", action="store_true", help="验证本机测速和文章生成，在内存中渲染")
    parser.add_argument("--sing-box", help="本机 sing-box 可执行文件的路径")
    args = parser.parse_args(argv)
    if args.dry_run and not args.generate_local:
        parser.error("--dry-run 需要与 --generate-local 一起使用")
    if args.repo_root and not (args.generate_local or args.publish_local):
        parser.error("--repo-root 需要与 --generate-local 或 --publish-local 一起使用")
    if args.check_only or args.generate_local or args.publish_local:
        executable = args.sing_box or shutil.which("sing-box")
        try:
            if args.publish_local:
                return publish_local_post(executable, blog_root=args.repo_root)
            if args.generate_local:
                return generate_local_post(executable, blog_root=args.repo_root, dry_run=args.dry_run)
            return check_local_nodes(executable)
        except (RuntimeError, OSError, ValueError) as exc:
            print(f"本机任务失败：{exc}")
            return 1
    if args.sing_box is not None:
        parser.error("--sing-box 需要与 --check-only、--generate-local 或 --publish-local 一起使用")
    generate_markdown()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
