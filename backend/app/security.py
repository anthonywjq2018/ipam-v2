# -*- coding: utf-8 -*-
"""安全模块：口令哈希（PBKDF2）、JWT、对称加密（交换机口令）。"""
import datetime as dt
import hashlib
import hmac
import os
import re
from typing import Optional, Tuple

import jwt
from cryptography.fernet import Fernet

from .settings import load_config

_PBKDF2_ITER = 200_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITER)
    return "pbkdf2_sha256${}${}${}".format(_PBKDF2_ITER, salt.hex(), dk.hex())


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def check_password_strength(password: str) -> Tuple[bool, str]:
    if len(password) < 8:
        return False, "新密码长度至少 8 位"
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return False, "新密码需同时包含字母和数字"
    return True, ""


def create_token(user, expires_hours: int = 12) -> str:
    payload = {
        "uid": user.id,
        "username": user.username,
        "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=expires_hours),
    }
    secret = load_config().get("secret_key") or ""
    return jwt.encode(payload, secret, algorithm="HS256")


def decode_token(token: str) -> dict:
    secret = load_config().get("secret_key") or ""
    return jwt.decode(token, secret, algorithms=["HS256"])


def _fernet() -> Fernet:
    key = load_config().get("fernet_key")
    if not key:
        raise RuntimeError("加密密钥尚未初始化")
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_secret(plain: str) -> str:
    if not plain:
        return ""
    return _fernet().encrypt(plain.encode("utf-8")).decode()


def decrypt_secret(enc: Optional[str]) -> str:
    if not enc:
        return ""
    try:
        return _fernet().decrypt(enc.encode()).decode("utf-8")
    except Exception:
        return ""


def csv_safe(v) -> str:
    """CSV 导出防公式注入:以 = + - @ 开头的单元格前置单引号,
    防止 Excel/WPS 打开时把内容当公式执行。"""
    s = "" if v is None else str(v)
    if s[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s
