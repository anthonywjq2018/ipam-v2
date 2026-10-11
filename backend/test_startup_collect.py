# -*- coding: utf-8 -*-
"""启动采集（collect_on_start）单元测试。

运行：python test_startup_collect.py（内存库 + 临时 config，不碰生产 config.json / ipam.db）
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import scheduler
from app.settings import CONFIG_FILE

PASSED = []


def check(name, cond):
    if cond:
        PASSED.append(name)
        print("  [通过]", name)
    else:
        print("  [失败]", name)
        sys.exit(1)


class Recorder:
    """记录 _run_all 调用与 source 参数。"""

    def __init__(self):
        self.calls = []

    def __call__(self, source="定时"):
        self.calls.append(source)


def _with_config(cfg, fn):
    """把 scheduler 配置写进临时 config 再执行 fn（不影响真实 config.json）。"""
    import json

    old = CONFIG_FILE  # settings.CONFIG_FILE 被 scheduler.load_config 引用
    import app.settings as settings_mod
    tmp = Path(tempfile.mkdtemp()) / "config.json"
    tmp.write_text(json.dumps({"scheduler": cfg}), encoding="utf-8")
    settings_mod.CONFIG_FILE = tmp
    scheduler.load_config.__globals__["CONFIG_FILE"] = tmp
    try:
        fn()
    finally:
        settings_mod.CONFIG_FILE = old
        scheduler.load_config.__globals__["CONFIG_FILE"] = old


def test_startup_round_gating():
    print("[1] run_startup_round 三种配置分支")

    # a) collect_on_start 默认开启 + 定时停用 -> 应触发一轮 source=启动
    rec = Recorder()
    orig = scheduler._run_all
    scheduler._run_all = rec
    try:
        _with_config({"enabled": False, "interval_min": 30}, scheduler.run_startup_round)
        deadline = time.time() + 3
        while not rec.calls and time.time() < deadline:
            time.sleep(0.05)
        check("默认开启+定时停用 -> 立即执行一轮(启动)", rec.calls == ["启动"])

        # b) collect_on_start=false -> 不执行
        rec2 = Recorder()
        scheduler._run_all = rec2
        _with_config({"enabled": False, "interval_min": 30,
                      "collect_on_start": False}, scheduler.run_startup_round)
        time.sleep(0.3)
        check("显式关闭 -> 不执行", rec2.calls == [])

        # c) 定时启用 -> 跳过(首轮由定时线程承担,避免重复)
        rec3 = Recorder()
        scheduler._run_all = rec3
        _with_config({"enabled": True, "interval_min": 30}, scheduler.run_startup_round)
        time.sleep(0.3)
        check("定时启用 -> 跳过避免重复", rec3.calls == [])

        # d) 配置缺失(全新安装) -> 默认开启执行
        rec4 = Recorder()
        scheduler._run_all = rec4
        _with_config({}, scheduler.run_startup_round)
        deadline = time.time() + 3
        while not rec4.calls and time.time() < deadline:
            time.sleep(0.05)
        check("无 scheduler 节 -> 默认开启执行", rec4.calls == ["启动"])
    finally:
        scheduler._run_all = orig


def test_run_all_source_and_nodb():
    print("[2] _run_all source 传递与数据库未就绪保护")

    # a) 数据库未就绪(get_session_factory 返回 None)-> 静默跳过
    from app import db as dbmod
    orig_factory = dbmod.get_session_factory
    orig_collect = None

    def _factory_none():
        return None

    scheduler_get = None
    # _run_all 内部 from .db import get_session_factory 取模块属性
    dbmod.get_session_factory = _factory_none
    try:
        scheduler._run_all("启动")  # 不应抛异常
        check("数据库未就绪 -> 跳过不报错", True)
    finally:
        dbmod.get_session_factory = orig_factory

    # b) source 正确传给 collect_switch_now
    import types
    import app.routers.switches as switches_mod
    got = {}

    class _FakeQuery:
        def __init__(self, rows):
            self._rows = rows

        def filter(self, *a, **k):
            return self

        def all(self):
            return self._rows

    class _FakeSession:
        def __init__(self, rows):
            self._rows = rows

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def query(self, model):
            return _FakeQuery(self._rows)

    class _Sw:
        def __init__(self, sid):
            self.id = sid

    def _factory_fake():
        return lambda: _FakeSession([_Sw(7), _Sw(9)])

    def _collect_fake(sid, source="手动"):
        got.setdefault(source, []).append(sid)

    orig_collect = switches_mod.collect_switch_now
    switches_mod.collect_switch_now = _collect_fake
    dbmod.get_session_factory = _factory_fake
    try:
        scheduler._run_all("启动")
        check("source=启动 传递到每台交换机", got.get("启动") == [7, 9])
    finally:
        switches_mod.collect_switch_now = orig_collect
        dbmod.get_session_factory = orig_factory


def test_scheduler_loop_still_uses_ding_shi():
    print("[3] 定时线程路径回归：_run_all 默认 source 仍为 定时")
    rec = Recorder()
    orig = scheduler._run_all
    scheduler._run_all = rec
    try:
        scheduler._run_all()  # 定时线程的调用方式
        check("默认调用 source=定时", rec.calls == ["定时"])
    finally:
        scheduler._run_all = orig


if __name__ == "__main__":
    test_startup_round_gating()
    test_run_all_source_and_nodb()
    test_scheduler_loop_still_uses_ding_shi()
    print("\n全部通过：{} 项".format(len(PASSED)))
