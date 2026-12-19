# -*- coding: utf-8 -*-
"""升级/恢复期间的全局维护状态。

进程内共享：写接口在维护模式下返回 409，避免升级备份或换文件期间还有
Web 请求写数据库、配置或备份目录。服务重启后新进程自动解除。
"""
import threading
import time

_lock = threading.Lock()
_state = {"active": False, "reason": "", "started_at": 0.0}


def begin(reason: str) -> None:
    with _lock:
        _state.update(active=True, reason=reason, started_at=time.time())


def end() -> None:
    with _lock:
        _state.update(active=False, reason="", started_at=0.0)


def is_active() -> bool:
    with _lock:
        return bool(_state["active"])


def snapshot() -> dict:
    with _lock:
        active = bool(_state["active"])
        started = float(_state["started_at"] or 0)
        return {
            "active": active,
            "reason": _state["reason"] if active else "",
            "started_at": (time.strftime("%Y-%m-%d %H:%M:%S",
                                         time.localtime(started))
                           if started else ""),
        }

