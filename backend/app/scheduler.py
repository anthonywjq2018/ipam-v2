# -*- coding: utf-8 -*-
"""定时 ARP 采集调度器。

配置保存在 config.json 的 scheduler 节:
    {"enabled": true, "interval_min": 30}
启用后每到间隔对全部「启用」状态的交换机自动执行一次采集
(与手动采集共用入口:历史保留、离线标记、自动建网段)。
"""
import threading
import time

from .settings import load_config

_stop = threading.Event()
_thread = None
_next_at = 0.0  # 下次执行的时间戳;0 表示待重新计算(通常触发立即执行)


def start() -> None:
    """启动调度线程(幂等;配置停用时线程空转,不执行采集)。"""
    global _thread
    stop()
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="ipam-scheduler")
    _thread.start()


def stop() -> None:
    _stop.set()


def on_config_changed() -> None:
    """配置变更后调用:重置计时,让新间隔尽快生效。"""
    global _next_at
    _next_at = 0.0


def run_startup_round() -> None:
    """启动采集:服务启动后立即对全部「启用」交换机执行一轮。

    由 config.json scheduler.collect_on_start 控制(默认开启)。
    定时采集启用时调度线程启动即执行首轮,此时跳过避免同机重复采集。
    """
    try:
        cfg = load_config().get("scheduler") or {}
        if not cfg.get("collect_on_start", True):
            return
        if cfg.get("enabled"):
            return  # 定时线程的"首次启用立即执行"即本轮
        threading.Thread(target=_run_all, args=("启动",),
                         daemon=True, name="ipam-startup-collect").start()
    except Exception:
        pass  # 启动采集失败不影响服务启动


def _loop() -> None:
    global _next_at
    while not _stop.wait(1):
        try:
            cfg = load_config().get("scheduler") or {}
            if not cfg.get("enabled"):
                _next_at = 0.0
                continue
            interval = max(1, int(cfg.get("interval_min") or 30)) * 60
            now = time.time()
            if _next_at <= 0:
                _next_at = now + interval
                _run_all()  # 首次启用立即执行一次
            elif now >= _next_at:
                _next_at = now + interval
                _run_all()
        except Exception:
            # 调度循环自身不允许中断;单轮失败等下一轮
            _next_at = time.time() + 60


def _run_all(source: str = "定时") -> None:
    from .db import get_session_factory
    from .models import Switch
    from .routers.switches import collect_switch_now

    Session = get_session_factory()
    if Session is None:
        return  # 数据库未就绪(如全新安装未选存储方案),本轮跳过
    with Session() as db:
        ids = [sw.id for sw in
               db.query(Switch).filter(Switch.enabled.is_(True)).all()]
    for sid in ids:
        try:
            collect_switch_now(sid, source=source)
        except Exception:
            pass  # 单台失败继续;详情见该交换机的采集日志
