# -*- coding: utf-8 -*-
"""访问控制：本机免密，其他主机用浏览器自带的登录框输入访问密码。"""
from __future__ import annotations

import base64
import hmac
import json
import secrets
import socket
from pathlib import Path

LOCAL_HOSTS = {"127.0.0.1", "::1"}


def load_password(path: Path) -> str:
    """读取访问密码，文件不存在时生成一个。密码留空表示不校验。"""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"password": secrets.token_urlsafe(9)}, indent=2), encoding="utf-8")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return str(data.get("password") or "")


def is_allowed(client_ip: str, authorization: str, password: str) -> bool:
    if not password or client_ip in LOCAL_HOSTS:
        return True
    scheme, _, encoded = (authorization or "").partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        _, _, supplied = base64.b64decode(encoded).decode("utf-8").partition(":")
    except (ValueError, UnicodeDecodeError):
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), password.encode("utf-8"))


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            return sock.getsockname()[0]
    except OSError:
        return ""
