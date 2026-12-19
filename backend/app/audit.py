# -*- coding: utf-8 -*-
"""关键操作审计。日志写入失败不应影响业务请求本身。

来源 IP 不用在每个接口里手工传：main.py 的中间件在每个请求开始时记下客户端地址，
这里写日志时自动取用（没有请求上下文时——比如服务启动时补记升级结果——就是空的）。
"""
import contextvars
import json

from .db import get_session_factory
from .models import AuditLog

_request_ip = contextvars.ContextVar("ipam_request_ip", default="")


def set_request_ip(ip) -> None:
    _request_ip.set(str(ip or "")[:64])


def log(action: str, user=None, target: str = "", detail="", ip: str = "",
        username: str = "", role: str = "") -> None:
    try:
        if user is not None:
            username = getattr(user, "username", "") or username
            role = getattr(user, "role", "") or role
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        factory = get_session_factory()
        if factory is None:
            return
        with factory() as db:
            db.add(AuditLog(
                username=str(username or "")[:64],
                role=str(role or "")[:16],
                action=str(action or "")[:64],
                target=str(target or "")[:255],
                detail=str(detail or "")[:4000],
                ip=str(ip or _request_ip.get() or "")[:64],
            ))
            db.commit()
    except Exception:
        pass
