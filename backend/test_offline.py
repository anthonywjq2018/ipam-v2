# -*- coding: utf-8 -*-
"""离线端到端测试：SQLite 替代 MySQL，验证 登录/强制改密/子网/网格/登记 全链路。

运行：python test_offline.py（不依赖 MySQL，不影响 config.json）
"""
import sys
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as dbmod
from app.main import app
from app.security import hash_password
from app.settings import load_config, save_config

STATE = {}


def _setup_sqlite():
    from sqlalchemy.pool import StaticPool

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    # 与生产一致:开启外键约束,使 ondelete=CASCADE 生效
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False,
                           expire_on_commit=False, future=True)
    dbmod._state.update(engine=engine, session_factory=factory,
                        ready=True, error=None)
    dbmod.Base.metadata.create_all(engine)
    dbmod.seed_ip_fields()
    with factory() as s:
        from app.models import User
        s.add(User(username="admin", password_hash=hash_password("Admin@123"),
                   must_change_password=True, display_name="Administrator"))
        s.commit()
    # 测试环境：选择 sqlite 存储时不创建真实文件库，复用内存引擎
    dbmod.init_sqlite_engine = lambda: dbmod._state["engine"]


def _seed_fake_arp():
    """绕过 SSH，直接写入两条模拟 ARP 表项。"""
    from datetime import datetime
    from app.models import ArpEntry, Switch
    with dbmod._state["session_factory"]() as s:
        sw = s.query(Switch).first()
        s.add_all([
            ArpEntry(switch_id=sw.id, ip="192.168.1.10",
                     mac="548998b63f1a", vlan="10", interface="GE1/0/1",
                     collected_at=datetime.now()),
            ArpEntry(switch_id=sw.id, ip="192.168.1.11",
                     mac="548998b63f1b", vlan="10", interface="GE1/0/2",
                     collected_at=datetime.now()),
        ])
        s.commit()


def run():
    from fastapi.testclient import TestClient

    failures = []

    def check(name, cond, extra=""):
        print(("  PASS  " if cond else "  FAIL  ") + name + (" " + extra if extra else ""))
        if not cond:
            failures.append(name)

    orig_chosen = load_config().get("storage_chosen")

    with TestClient(app) as client:  # lifespan: 仅生成密钥, 无 db 配置
        _setup_sqlite()

        _cfg = load_config()
        _cfg["storage_chosen"] = False
        save_config(_cfg)

        r = client.get("/api/setup/status")
        check("status 200", r.status_code == 200, r.text[:80])

        r = client.post("/api/auth/login",
                        json={"username": "admin", "password": "wrong"})
        check("login wrong pw -> 401", r.status_code == 401, r.text[:60])

        r = client.post("/api/auth/login",
                        json={"username": "admin", "password": "Admin@123"})
        check("login ok", r.status_code == 200 and r.json()["must_change_password"] is True)
        tok = r.json()["token"]
        H = {"Authorization": "Bearer " + tok}

        r = client.get("/api/subnets", headers=H)
        check("biz blocked before pwd change -> 403",
              r.status_code == 403 and r.json().get("code") == "PWD_CHANGE_REQUIRED")

        r = client.post("/api/auth/change-password", headers=H,
                        json={"old_password": "Admin@123", "new_password": "short"})
        check("weak new pw -> 400", r.status_code == 400, r.text[:60])

        r = client.post("/api/auth/change-password", headers=H,
                        json={"old_password": "Admin@123", "new_password": "Admin@456"})
        check("change pwd ok", r.status_code == 200)

        # —— 新流程：改密后、选择存储方案前，业务接口应被拦截 ——
        r = client.get("/api/subnets", headers=H)
        check("biz blocked before storage choice", r.status_code == 403, r.text[:60])
        r = client.post("/api/setup/storage", json={"type": "sqlite"}, headers=H)
        check("choose sqlite storage", r.status_code == 200, r.text[:60])

        r = client.get("/api/subnets", headers=H)
        check("biz ok after pwd change", r.status_code == 200)

        r = client.post("/api/subnets", headers=H, json={
            "name": "办公网", "cidr": "192.168.1.3/24", "gateway": "192.168.1.1",
            "description": "测试子网"})
        check("create subnet (auto-align .0)", r.status_code in (200, 201), r.text[:80])

        r = client.post("/api/subnets", headers=H,
                        json={"name": "重复", "cidr": "192.168.1.0/24"})
        check("duplicate cidr -> 400", r.status_code == 400)

        r = client.post("/api/subnets", headers=H,
                        json={"name": "过大", "cidr": "10.0.0.0/8"})
        check("mask out of range -> 400", r.status_code == 400)

        r = client.put("/api/subnets/1", headers=H, json={
            "name": "办公网（改）", "cidr": "192.168.1.0/24",
            "gateway": "192.168.1.1", "description": "编辑后的描述"})
        check("update subnet (PUT)", r.status_code == 200, r.text[:80])

        r = client.put("/api/subnets/1", headers=H, json={
            "name": "X", "cidr": "192.168.2.0/24"})
        check("update subnet cidr immutable -> 400", r.status_code == 400)

        r = client.post("/api/switches", headers=H, json={
            "name": "SW-Core", "ip": "10.255.0.2", "vendor": "huawei",
            "username": "netops", "password": "Ssh@Pass1"})
        check("create switch", r.status_code in (200, 201), r.text[:80])
        swid = r.json()["id"]

        _seed_fake_arp()

        r = client.get("/api/subnets/1/grid", headers=H)
        g = r.json()

        r = client.get("/api/subnets/tree", headers=H)
        tree = r.json()
        sw0 = tree["switches"][0]
        check("tree by switch", r.status_code == 200
              and sw0["name"] == "SW-Core"
              and sw0["vlans"][0]["vlan"] == "10"
              and sw0["vlans"][0]["subnets"][0]["cidr"] == "192.168.1.0/24",
              r.text[:100])
        check("tree covered, no orphan", tree["orphan_subnets"] == []
              and sw0["vlans"][0]["count"] == 2)

        cells = {c["ip"]: c for b in g["blocks"] for c in b["cells"]}
        check("grid 200 & 256 cells", r.status_code == 200
              and sum(len(b["cells"]) for b in g["blocks"]) == 256)
        check("grid nav flows", any(
            f["switch"] == "SW-Core" and f["vlan"] == "10"
            and f["subnet"] == 1 and f["count"] == 2
            for f in g["nav"]["flows"]), str(g["nav"]["flows"]))
        check(".0 is special", cells["192.168.1.0"]["status"] == "special")
        check(".255 is special", cells["192.168.1.255"]["status"] == "special")
        check(".10 in_use with arp", cells["192.168.1.10"]["status"] == "in_use"
              and cells["192.168.1.10"]["arp"][0]["mac"] == "548998b63f1a")
        check(".1 gateway mark", cells["192.168.1.1"]["is_gateway"] is True)
        check(".50 free", cells["192.168.1.50"]["status"] == "free")

        r = client.patch("/api/subnets/1/ips/192.168.1.50", headers=H,
                         json={"status": "reserved", "hostname": "web-01",
                               "description": "门户网站"})
        check("patch ip -> reserved", r.status_code == 200, r.text[:80])

        r = client.get("/api/subnets/1/grid", headers=H)
        cells = {c["ip"]: c for b in r.json()["blocks"] for c in b["cells"]}
        check(".50 reserved after patch",
              cells["192.168.1.50"]["status"] == "reserved")

        r = client.get("/api/subnets/1/export", headers=H)
        check("csv export", r.status_code == 200 and "192.168.1.10" in r.text)

        r = client.get("/api/switches/%d/entries" % swid, headers=H)
        check("switch entries list", r.status_code == 200
              and r.json()["total"] == 2)
        r = client.get("/api/switches/%d/entries?keyword=192.168.1.1" % swid,
                       headers=H)
        j = r.json()
        check("entries keyword by ip (no concat)",
              r.status_code == 200 and j["total"] == 2
              and all("192.168.1.1" in x["ip"] for x in j["items"]),
              str(j.get("total")))
        r = client.get("/api/switches/%d/entries?keyword=548998" % swid,
                       headers=H)
        check("entries keyword by mac prefix",
              r.status_code == 200 and r.json()["total"] == 2)

        # —— 历史保留：采集 upsert 不删除，消失的地址标记离线 ——
        from app.models import Switch as _Switch
        from app.routers.switches import _apply_arp_upsert

        with dbmod._state["session_factory"]() as sdb:
            sw = sdb.query(_Switch).first()
            stat = _apply_arp_upsert(sdb, sw, [
                {"ip": "192.168.1.10", "mac": "548998b63f1a", "vlan": "10", "interface": "GE1/0/1"},
                {"ip": "192.168.1.12", "mac": "548998b63f1c", "vlan": "10", "interface": "GE1/0/3"},
            ], datetime.now())
            sdb.commit()
        check("upsert keeps missing ip offline", stat["online"] == 2
              and stat["offline"] == 1 and stat["total"] == 3, str(stat))

        r = client.get("/api/subnets/1/grid", headers=H)
        cells = {c["ip"]: c for b in r.json()["blocks"] for c in b["cells"]}
        check("offline cell status", cells["192.168.1.11"]["status"] == "offline"
              and cells["192.168.1.10"]["status"] == "in_use"
              and cells["192.168.1.12"]["status"] == "in_use",
              cells["192.168.1.11"]["status"])

        with dbmod._state["session_factory"]() as sdb:
            sw = sdb.query(_Switch).first()
            stat = _apply_arp_upsert(sdb, sw, [
                {"ip": "192.168.1.11", "mac": "548998b63f1b", "vlan": "10", "interface": "GE1/0/2"},
            ], datetime.now())
            sdb.commit()
        check("revive offline ip", stat["online"] == 1 and stat["offline"] == 2, str(stat))

        # —— IP 冲突检测 + MAC 厂商识别（OUI） ——
        from app.oui import vendor_of
        check("oui known vendors", vendor_of("54:89:98:B6:3F:1A") == "华为"
              and vendor_of("00-00-0C-11-22-33") == "思科"
              and vendor_of("00E04CaaBBCC") is not None,
              str((vendor_of("548998B63F1A"), vendor_of("00000C112233"))))
        check("oui bad input -> None", vendor_of("") is None
              and vendor_of(None) is None and vendor_of("xyz") is None)

        r = client.post("/api/switches", headers=H, json={
            "name": "SW-Access", "ip": "10.255.0.3", "vendor": "h3c",
            "username": "netops", "password": "Ssh@Pass1"})
        sw2id = r.json()["id"]
        with dbmod._state["session_factory"]() as sdb:
            # SW-Core 的 .10 恢复在线,再由 SW-Access 用不同 MAC 上报同一 IP → 冲突
            _apply_arp_upsert(sdb, sdb.query(_Switch).filter_by(name="SW-Core").one(), [
                {"ip": "192.168.1.10", "mac": "548998b63f1a",
                 "vlan": "10", "interface": "GE1/0/1"},
                {"ip": "192.168.1.11", "mac": "548998b63f1b",
                 "vlan": "10", "interface": "GE1/0/2"},
            ], datetime.now())
            sw2 = sdb.get(_Switch, sw2id)
            _apply_arp_upsert(sdb, sw2, [
                {"ip": "192.168.1.10", "mac": "00000c112233",
                 "vlan": "10", "interface": "GE1/0/9"},
            ], datetime.now())
            sdb.commit()

        r = client.get("/api/subnets/1/grid", headers=H)
        g4 = r.json()
        cells = {c["ip"]: c for b in g4["blocks"] for c in b["cells"]}
        check("conflict cell flagged", cells["192.168.1.10"]["conflict"] is True
              and g4["totals"]["conflicts"] == 1,
              str(g4["totals"]))
        check("no false conflict", cells["192.168.1.11"]["conflict"] is False
              and cells["192.168.1.12"]["conflict"] is False)
        check("grid arp vendor attached",
              any(a.get("vendor") == "华为" for a in cells["192.168.1.10"]["arp"])
              and any(a.get("vendor") == "思科" for a in cells["192.168.1.10"]["arp"]),
              str(cells["192.168.1.10"]["arp"]))

        r = client.get("/api/switches/%d/entries" % swid, headers=H)
        it = [i for i in r.json()["items"] if i["ip"] == "192.168.1.10"][0]
        check("arp entries conflict+vendor", it["conflict"] is True
              and it["vendor"] == "华为", str(it))
        r = client.get("/api/switches/%d/entries" % sw2id, headers=H)
        it2 = r.json()["items"][0]
        check("second switch conflict too", it2["conflict"] is True
              and it2["vendor"] == "思科", str(it2))

        r = client.get("/api/subnets/1/export", headers=H)
        check("csv conflict+vendor columns", "冲突" in r.text
              and "厂商" in r.text and "⚠ 冲突" in r.text and "思科" in r.text)

        # 清理:删除冲突对端交换机,冲突标记应随之消失
        r = client.delete("/api/switches/%d" % sw2id, headers=H)
        check("cleanup conflict switch", r.status_code == 200)
        r = client.get("/api/subnets/1/grid", headers=H)
        cells = {c["ip"]: c for b in r.json()["blocks"] for c in b["cells"]}
        check("conflict cleared after cleanup",
              cells["192.168.1.10"]["conflict"] is False
              and r.json()["totals"]["conflicts"] == 0)

        # —— 设备时间线:采集 upsert 自动记录 上线/离线/MAC 变更 事件 ——
        r = client.get("/api/timeline?ip=192.168.1.10", headers=H)
        evs = [i["event"] for i in r.json().get("items", [])]
        check("timeline events recorded", r.status_code == 200
              and "online" in evs and "offline" in evs, str(evs))

        with dbmod._state["session_factory"]() as sdb:
            _apply_arp_upsert(sdb, sdb.query(_Switch).filter_by(name="SW-Core").one(), [
                {"ip": "192.168.1.10", "mac": "00000c112233",
                 "vlan": "10", "interface": "GE1/0/1"},
            ], datetime.now())
            sdb.commit()
        r = client.get("/api/timeline?ip=192.168.1.10", headers=H)
        top = (r.json().get("items") or [{}])[0]
        check("timeline mac_change with vendors",
              top.get("event") == "mac_change"
              and top.get("old_mac") == "548998b63f1a"
              and top.get("old_vendor") == "华为"
              and top.get("vendor") == "思科", str(top))
        r = client.get("/api/timeline?ip=not-an-ip", headers=H)
        check("timeline bad ip -> 400", r.status_code == 400)

        # —— 仪表盘运行告警:IP 冲突 + 已登记设备离线 ——
        # 此刻 .11 已被上一轮 upsert 置为离线(曾有 ARP 历史),给它登记 → 应产生离线告警
        r = client.patch("/api/subnets/1/ips/192.168.1.11", headers=H,
                         json={"status": "registered", "hostname": "打印机-301"})
        r = client.post("/api/switches", headers=H, json={
            "name": "SW-Alert", "ip": "10.255.0.4", "vendor": "huawei",
            "username": "netops", "password": "Ssh@Pass1"})
        sw3id = r.json()["id"]
        with dbmod._state["session_factory"]() as sdb:
            _apply_arp_upsert(sdb, sdb.get(_Switch, sw3id), [
                {"ip": "192.168.1.10", "mac": "001882cafe01",
                 "vlan": "10", "interface": "GE1/0/1"},
            ], datetime.now())
            sdb.commit()

        r = client.get("/api/stats/alerts", headers=H)
        al = r.json()
        check("alerts conflict + offline counts",
              al["counts"]["conflicts"] == 1 and al["counts"]["offline"] >= 1
              and any(x["ip"] == "192.168.1.11" for x in al["offline"]),
              str(al["counts"]))
        off11 = [x for x in al["offline"] if x["ip"] == "192.168.1.11"][0]
        check("offline alert detail", off11["hostname"] == "打印机-301"
              and off11["last_seen_at"] and off11["offline_hours"] is not None
              and off11["subnet"]["id"] == 1, str(off11))
        c0 = al["conflicts"][0]
        check("conflict alert detail", c0["ip"] == "192.168.1.10"
              and len(c0["macs"]) == 2
              and {m["vendor"] for m in c0["macs"]} == {"华为", "思科"}
              and c0["subnet"]["id"] == 1, str(c0))
        client.delete("/api/switches/%d" % sw3id, headers=H)

        # —— 仪表盘设备上下线通知:最近 24 小时 + 分页 ——
        r = client.get("/api/stats/notifications?page=1&size=50", headers=H)
        nt = r.json()
        evs = nt.get("items") or []
        check("notifications online/offline events",
              len(evs) > 0 and nt["total"] >= len(evs)
              and all(x["event"] in ("online", "offline") for x in evs)
              and all(x["switch_name"] and x["occurred_at"] for x in evs)
              and evs[0]["occurred_at"] >= evs[-1]["occurred_at"],  # 新事件在前
              "total=%s len=%s" % (nt.get("total"), len(evs)))
        off11 = [x for x in evs if x["ip"] == "192.168.1.11" and x["event"] == "offline"]
        check("notification offline remark + subnet",
              off11 and off11[0]["remark"] == "打印机-301"
              and off11[0]["subnet"]["id"] == 1, str(off11[:1]))
        r = client.get("/api/stats/notifications?page=1&size=1", headers=H)
        nt1 = r.json()
        check("notifications pagination",
              len(nt1["items"]) == 1 and nt1["pages"] == nt1["total"]
              and nt1["items"][0]["ip"] == evs[0]["ip"], str(nt1.get("pages")))
        r = client.get("/api/stats/notifications?page=2&size=1", headers=H)
        check("notifications page 2 offset",
              r.json()["items"][0]["ip"] == evs[1]["ip"])
        # 超过 24 小时的事件不展示(2 天前与 10 天前均应被过滤)
        from datetime import timedelta
        from app.models import ArpEvent as _Ev
        with dbmod._state["session_factory"]() as sdb:
            for _ip, _days in (("192.168.1.98", 2), ("192.168.1.99", 10)):
                sdb.add(_Ev(ip=_ip, event="online", mac="548998b63f9%s" % _ip[-2:],
                            switch_id=swid, switch_name="SW-Core",
                            occurred_at=datetime.now() - timedelta(days=_days)))
            sdb.commit()
        r = client.get("/api/stats/notifications?page=1&size=50", headers=H)
        old_total = r.json()["total"]
        check("notifications 24h window filters old events",
              old_total == nt["total"]
              and all(x["ip"] not in ("192.168.1.98", "192.168.1.99")
                      for x in r.json()["items"]),
              "old=%s new=%s" % (nt["total"], old_total))

        # —— MAC 换 IP 检测 + 手动确认（一次性交换机,不污染主线数据） ——
        r = client.post("/api/switches", headers=H, json={
            "name": "SW-MC", "ip": "10.255.0.5", "vendor": "huawei",
            "username": "netops", "password": "Ssh@Pass1"})
        swmc = r.json()["id"]
        with dbmod._state["session_factory"]() as sdb:
            stat = _apply_arp_upsert(sdb, sdb.get(_Switch, swmc), [
                {"ip": "192.168.1.12", "mac": "548998b63f1c",
                 "vlan": "10", "interface": "GE1/0/3"},
            ], datetime.now())  # SW-MC 上线 .12
            sdb.commit()
        with dbmod._state["session_factory"]() as sdb:
            stat = _apply_arp_upsert(sdb, sdb.get(_Switch, swmc), [
                {"ip": "192.168.1.14", "mac": "548998b63f1c",
                 "vlan": "10", "interface": "GE1/0/3"},
            ], datetime.now())  # 同一 MAC 挪到 .14,.12 翻离线
            sdb.commit()
        check("mac-ip change detected on upsert", stat["ip_changes"] == 1, str(stat))
        r = client.get("/api/stats/mac-changes", headers=H)
        mc = r.json()
        hit = [x for x in mc["items"] if x["old_ip"] == "192.168.1.12"
               and x["new_ip"] == "192.168.1.14"]
        check("mac-change pending item detail",
              hit and hit[0]["mac"] == "548998b63f1c"
              and hit[0]["vendor"] == "华为"
              and hit[0]["switch_name"] == "SW-MC"
              and hit[0]["confirmed"] is False
              and hit[0]["subnet"]["id"] == 1, str(hit[:1]))
        cid = hit[0]["id"]
        r = client.post("/api/stats/mac-changes/%d/confirm" % cid, headers=H)
        check("mac-change confirm ok", r.status_code == 200 and r.json()["ok"])
        r = client.get("/api/stats/mac-changes", headers=H)
        check("confirmed item leaves pending list",
              all(x["id"] != cid for x in r.json()["items"]))
        r = client.get("/api/stats/mac-changes?show_all=1", headers=H)
        done = [x for x in r.json()["items"] if x["id"] == cid]
        check("confirmed item kept in audit list",
              done and done[0]["confirmed"] is True and done[0]["confirmed_by"] == "admin",
              str(done[:1]))
        r = client.post("/api/stats/mac-changes/99999/confirm", headers=H)
        check("mac-change confirm 404", r.status_code == 404)
        client.delete("/api/switches/%d" % swmc, headers=H)

        # —— 字段管理 ——
        r = client.get("/api/fields", headers=H)
        fitems = r.json()["items"]
        check("default 4 fields", r.status_code == 200 and len(fitems) == 4
              and [f["key"] for f in fitems] ==
              ["room", "person", "department", "terminal_type"], str(fitems))

        r = client.patch("/api/subnets/1/ips/192.168.1.50", headers=H,
                         json={"status": "reserved", "hostname": "web-01",
                               "fields": {"room": "301", "person": "张三"}})
        check("patch ip with fields", r.status_code == 200, r.text[:60])
        r = client.get("/api/subnets/1/grid", headers=H)
        g3 = r.json()
        cells = {c["ip"]: c for b in g3["blocks"] for c in b["cells"]}
        check("grid record fields resolved",
              (cells["192.168.1.50"]["record"]["fields"] or {}).get("room") == "301"
              and len(g3["fields"]) == 4, str(cells["192.168.1.50"]["record"]))

        r = client.get("/api/subnets/1/export", headers=H)
        check("csv includes field columns", r.status_code == 200
              and "房间号" in r.text and "301" in r.text)

        r = client.post("/api/fields", headers=H, json={"label": "资产编号"})
        check("create field", r.status_code == 200, r.text[:60])
        fid = r.json()["id"]
        r = client.put("/api/fields/%d" % fid, headers=H,
                       json={"label": "资产编号（扩展）", "enabled": False})
        check("update field", r.status_code == 200)
        r = client.get("/api/fields", headers=H)
        fmap = {f["id"]: f for f in r.json()["items"]}
        check("field updated state", fmap[fid]["label"] == "资产编号（扩展）"
              and fmap[fid]["enabled"] is False)
        r = client.delete("/api/fields/%d" % fid, headers=H)
        check("delete field", r.status_code == 200
              and len(client.get("/api/fields", headers=H).json()["items"]) == 4)

        # —— 定时采集配置 ——
        r = client.post("/api/setup/scheduler", headers=H,
                        json={"enabled": True, "interval_min": 5})
        ok_sched = r.status_code == 200 and r.json()["scheduler"]["enabled"] is True
        client.post("/api/setup/scheduler", headers=H,
                    json={"enabled": False, "interval_min": 30})  # 立即还原
        check("save scheduler config", ok_sched, r.text[:80])

        # —— 采集后自动创建子网 ——
        from app.routers.switches import auto_create_subnets

        def _fake_entries():
            return [
                {"ip": "172.16.5.1", "mac": "", "vlan": "50", "interface": "Vlanif50"},
                {"ip": "172.16.5.10", "mac": "", "vlan": "50", "interface": "GE1/0/1"},
                {"ip": "172.16.6.20", "mac": "", "vlan": "60", "interface": "GE1/0/2"},
                {"ip": "172.16.6.21", "mac": "", "vlan": "61", "interface": "GE1/0/3"},
                {"ip": "192.168.1.77", "mac": "", "vlan": "10", "interface": "GE1/0/4"},
            ]

        with dbmod._state["session_factory"]() as sdb:
            n1 = auto_create_subnets(sdb, _fake_entries(), "SW-Core")
            sdb.commit()
            n2 = auto_create_subnets(sdb, _fake_entries(), "SW-Core")  # 幂等
            sdb.commit()
        check("auto create skips covered nets", n1 == 2, str(n1))  # 192.168.1.0/24 已存在
        check("auto create idempotent", n2 == 0, str(n2))

        r = client.get("/api/subnets", headers=H)
        items = {x["cidr"]: x for x in r.json()["items"]}
        check("auto subnets present", {"172.16.5.0/24", "172.16.6.0/24"} <= set(items))
        check("single-vlan name + gw inferred",
              items["172.16.5.0/24"]["name"] == "VLAN 50 · 自动发现"
              and items["172.16.5.0/24"]["gateway"] == "172.16.5.1",
              str(items.get("172.16.5.0/24")))
        check("multi-vlan name", items["172.16.6.0/24"]["name"] == "自动发现 · 172.16.6.0/24"
              and items["172.16.6.0/24"]["gateway"] is None)

        # 之前自动创建、网关留空的子网,后续采集携带 Vlanif 表项时补填网关
        with dbmod._state["session_factory"]() as sdb:
            n3 = auto_create_subnets(sdb, [
                {"ip": "172.16.6.1", "mac": "", "vlan": "60", "interface": "Vlanif60"},
                {"ip": "172.16.6.20", "mac": "", "vlan": "60", "interface": "GE1/0/2"},
            ], "SW-Core")
            sdb.commit()
        r = client.get("/api/subnets", headers=H)
        items = {x["cidr"]: x for x in r.json()["items"]}
        check("gateway backfilled on covered auto subnet",
              n3 == 0 and items["172.16.6.0/24"]["gateway"] == "172.16.6.1",
              str(items["172.16.6.0/24"]))

        r = client.get("/api/subnets/%d/grid" % items["172.16.5.0/24"]["id"], headers=H)
        check("auto subnet grid ready", r.status_code == 200
              and sum(len(b["cells"]) for b in r.json()["blocks"]) == 256)

        # 多子网并存时,老子网的网格不能被其他子网干扰(块数/用量保持自身)
        r = client.get("/api/subnets/1/grid", headers=H)
        g2 = r.json()
        check("subnet1 grid intact with multiple subnets",
              len(g2["blocks"]) == 1 and g2["totals"]["usable"] == 254
              and g2["totals"]["used"] >= 3, str(g2["totals"]))

        # —— 端口视图 + 接线表 ——
        from app.routers.switches import _apply_details
        with dbmod._state["session_factory"]() as sdb:
            _apply_details(sdb, sdb.query(_Switch).filter_by(name="SW-Core").one(), {
                "ports": [
                    {"ifname": "GE1/0/1", "link": "up", "pvid": "10"},
                    {"ifname": "GE1/0/2", "link": "down", "pvid": "20"},
                    {"ifname": "GE1/0/24", "link": "up", "pvid": ""},
                ],
                "macs": [
                    {"mac": "00000c112233", "vlan": "10", "ifname": "GE1/0/1"},
                    {"mac": "548998b63f1a", "vlan": "10", "ifname": "GE1/0/1"},
                ],
                "lldp": [
                    {"ifname": "GE1/0/24", "neighbor_name": "SW-Up",
                     "neighbor_port": "GE1/0/1"},
                ],
            }, datetime.now())
            sdb.commit()
        r = client.get("/api/switches/%d/ports" % swid, headers=H)
        pr = r.json()
        by_name = {p["ifname"]: p for p in pr["ports"]}
        check("ports view totals", r.status_code == 200
              and pr["totals"] == {"ports": 3, "up": 2, "lldp": 1, "macs": 2},
              str(pr.get("totals")))
        g1 = by_name["GE1/0/1"]
        with_ip = [m for m in g1["macs"] if m["ips"]]
        check("wiring mac -> ip with vendor", g1["mac_count"] == 2
              and len(with_ip) == 1
              and with_ip[0]["ips"][0]["ip"] == "192.168.1.10"
              and with_ip[0]["ips"][0]["online"] is True
              and with_ip[0]["vendor"] == "思科", str(with_ip))
        check("lldp neighbor shown", by_name["GE1/0/24"]["lldp"][0]["name"] == "SW-Up"
              and by_name["GE1/0/2"]["link"] == "down")

        # —— 端口备注:设置 / 展示 / 采集中保留 / 清空 ——
        r = client.put("/api/switches/%d/ports/note" % swid, headers=H,
                       json={"ifname": "GE1/0/1", "remark": "301 室 AP 上联"})
        check("port note set", r.status_code == 200 and r.json()["ok"])
        # 再次采集(端口表全删重建)后备注仍在
        with dbmod._state["session_factory"]() as sdb:
            chg = _apply_details(sdb, sdb.query(_Switch).filter_by(name="SW-Core").one(), {
                "ports": [
                    {"ifname": "GE1/0/1", "link": "up", "pvid": "10"},
                    {"ifname": "GE1/0/2", "link": "down", "pvid": "20"},
                    {"ifname": "GE1/0/24", "link": "up", "pvid": ""},
                ],
                "macs": [], "lldp": [],
            }, datetime.now())
            sdb.commit()
        check("port re-apply no false link events", chg == 0, str(chg))
        r = client.get("/api/switches/%d/ports" % swid, headers=H)
        by_name = {p["ifname"]: p for p in r.json()["ports"]}
        check("port note survives re-apply",
              by_name["GE1/0/1"]["remark"] == "301 室 AP 上联"
              and by_name["GE1/0/2"]["remark"] == "")

        # —— 端口状态变化:down→up 记事件并入告警 ——
        with dbmod._state["session_factory"]() as sdb:
            chg = _apply_details(sdb, sdb.query(_Switch).filter_by(name="SW-Core").one(), {
                "ports": [
                    {"ifname": "GE1/0/1", "link": "up", "pvid": "10"},
                    {"ifname": "GE1/0/2", "link": "up", "pvid": "20"},   # down → up
                    {"ifname": "GE1/0/24", "link": "down", "pvid": ""},  # up → down
                ],
                "macs": [], "lldp": [],
            }, datetime.now())
            sdb.commit()
        check("port link changes detected", chg == 2, str(chg))
        r = client.get("/api/stats/alerts", headers=H)
        al2 = r.json()
        check("alerts include port events",
              al2["counts"]["port_events"] == 2
              and {x["ifname"] for x in al2["port_events"]} == {"GE1/0/2", "GE1/0/24"}
              and all(x["occurred_at"] for x in al2["port_events"]),
              str(al2["counts"]))
        pev = [x for x in al2["port_events"] if x["ifname"] == "GE1/0/1"]
        check("port event carries remark",
              not pev,  # GE1/0/1 未变化不应出现
              str(pev))
        # 清空备注
        r = client.put("/api/switches/%d/ports/note" % swid, headers=H,
                       json={"ifname": "GE1/0/1", "remark": ""})
        r = client.get("/api/switches/%d/ports" % swid, headers=H)
        by_name = {p["ifname"]: p for p in r.json()["ports"]}
        check("port note cleared", by_name["GE1/0/1"]["remark"] == "")

        # —— CSV 批量导入 ——
        csv_data = ("IP,状态,主机名,描述,房间号,使用人\n"
                    "192.168.1.60,已登记,PC-60,测试导入,301,王五\n"
                    "192.168.1.61,已保留,,保留地址,,\n"
                    "999.9.9.9,已登记,坏行,,,\n")
        r = client.post("/api/subnets/import", headers=H,
                        files={"file": ("import.csv", csv_data.encode("utf-8"),
                                        "text/csv")})
        im = r.json()
        check("csv import counts", r.status_code == 200 and im["ok"] == 2
              and len(im["failed"]) == 1, str(im))
        r = client.get("/api/subnets/1/grid", headers=H)
        cells = {c["ip"]: c for b in r.json()["blocks"] for c in b["cells"]}
        check("csv import values landed",
              cells["192.168.1.60"]["status"] == "registered"
              and (cells["192.168.1.60"]["record"]["fields"] or {}).get("room") == "301"
              and (cells["192.168.1.60"]["record"]["fields"] or {}).get("person") == "王五"
              and cells["192.168.1.61"]["status"] == "reserved",
              str(cells["192.168.1.60"].get("record")))

        # —— 全局搜索 ——
        r = client.get("/api/search?q=192.168.1.6", headers=H)
        hits = {i["ip"] for i in r.json()["items"]}
        check("search by ip prefix", r.status_code == 200
              and {"192.168.1.60", "192.168.1.61"} <= hits, str(hits))
        r = client.get("/api/search?q=王五", headers=H)
        items = r.json()["items"]
        hits = {i["ip"] for i in items}
        check("search by field value", "192.168.1.60" in hits
              and any(i.get("matched_field") for i in items), str(hits))
        r = client.get("/api/search?q=548998", headers=H)
        hits = {i["ip"] for i in r.json()["items"]}
        check("search by mac", len(hits) >= 1, str(hits))

        # 清理导入的登记,保持后续断言环境
        for _ip in ("192.168.1.60", "192.168.1.61"):
            client.patch("/api/subnets/1/ips/%s" % _ip, headers=H,
                         json={"status": "free"})

        r = client.get("/api/stats", headers=H)
        check("stats 200", r.status_code == 200 and r.json()["totals"]["used"] >= 3,
              r.text[:100])

        r = client.get("/api/subnets/1/grid", headers=None)
        check("grid without token -> 401", r.status_code == 401)

        r = client.get("/api/switches/%d/logs" % swid, headers=H)
        check("logs endpoint", r.status_code == 200)

        # —— 清除离线地址:删离线记录/登记/历史 → 恢复空闲;在线地址拒绝(用例自建自清) ——
        from datetime import timedelta as _td
        from app.models import ArpEntry as _AE, ArpEvent as _AEv
        with dbmod._state["session_factory"]() as sdb:
            sdb.add(_AE(switch_id=swid, ip="192.168.1.77", mac="548998b63f77",
                        vlan="10", interface="GE1/0/7", online=False,
                        collected_at=datetime.now() - _td(days=40),
                        last_seen_at=datetime.now() - _td(days=30)))
            sdb.add_all([
                _AEv(ip="192.168.1.77", event="online", mac="548998b63f77",
                     switch_id=swid, switch_name="SW-Core",
                     occurred_at=datetime.now() - _td(days=40)),
                _AEv(ip="192.168.1.77", event="offline", mac="548998b63f77",
                     switch_id=swid, switch_name="SW-Core",
                     occurred_at=datetime.now() - _td(days=30)),
            ])
            sdb.commit()
        r = client.patch("/api/subnets/1/ips/192.168.1.77", headers=H,
                         json={"status": "registered", "hostname": "离职测试机",
                               "fields": {"person": "测试离职"}})
        check("clear: seed registered offline ip", r.status_code == 200, r.text[:60])
        r = client.delete("/api/subnets/1/ips/192.168.1.10", headers=H)
        check("clear online ip rejected -> 409", r.status_code == 409, str(r.status_code))
        r = client.delete("/api/subnets/1/ips/192.168.2.77", headers=H)
        check("clear ip outside subnet -> 400", r.status_code == 400, str(r.status_code))
        r = client.delete("/api/subnets/1/ips/not-an-ip", headers=H)
        check("clear bad ip -> 400", r.status_code == 400, str(r.status_code))
        r = client.delete("/api/subnets/1/ips/192.168.1.78", headers=H)
        check("clear ip without record -> 404", r.status_code == 404, str(r.status_code))
        r = client.get("/api/stats/alerts", headers=H)
        check("clear: seeded ip listed as registered-offline before",
              any(x["ip"] == "192.168.1.77" for x in r.json()["offline"]))
        r = client.delete("/api/subnets/1/ips/192.168.1.77", headers=H)
        check("clear offline ip ok",
              r.status_code == 200
              and r.json().get("cleared") == {"arp": 1, "events": 2, "record": True},
              r.text[:100])
        r = client.get("/api/subnets/1/grid", headers=H)
        cells = {c["ip"]: c for b in r.json()["blocks"] for c in b["cells"]}
        check("cleared ip becomes free with no arp/record",
              cells["192.168.1.77"]["status"] == "free"
              and cells["192.168.1.77"]["arp"] == []
              and cells["192.168.1.77"]["record"] is None,
              str(cells["192.168.1.77"]))
        check("online ip intact after rejected clear",
              cells["192.168.1.10"]["status"] == "in_use")
        r = client.get("/api/timeline?ip=192.168.1.77", headers=H)
        check("cleared ip timeline emptied", r.json()["items"] == [], r.text[:80])
        r = client.get("/api/stats/alerts", headers=H)
        check("cleared ip leaves offline alerts",
              not any(x["ip"] == "192.168.1.77" for x in r.json()["offline"]))
        r = client.delete("/api/subnets/1/ips/192.168.1.77", headers=H)
        check("clear twice -> 404", r.status_code == 404, str(r.status_code))
        r = client.delete("/api/subnets/1/ips/192.168.1.78", headers=None)
        check("clear without token -> 401", r.status_code == 401)

        # —— 数据治理:明细 / 登记率 / 离线超期 / 导出(须在级联删交换机之前) ——
        r = client.get("/api/governance/stats?days=30", headers=H)
        gs = r.json()
        t = gs["totals"]
        check("governance stats totals",
              r.status_code == 200 and t["devices"] >= 3
              and t["registered"] >= 1
              and t["devices"] == t["registered"] + t["unregistered"]
              and t["online"] + t["offline"] == t["devices"]
              and 0 <= t["rate"] <= 100
              and len(gs["subnets"]) >= 1
              and all("rate" in d for d in gs["subnets"]), str(t))
        r = client.get("/api/governance/ips?reg=no&size=5", headers=H)
        gi = r.json()
        check("governance ips unregistered filter",
              gi["total"] >= 1 and len(gi["items"]) <= 5
              and all(x["registered"] is False for x in gi["items"])
              and gi["fields"], str(gi.get("total")))
        r = client.get("/api/governance/ips?keyword=548998&reg=no", headers=H)
        gi2 = r.json()
        check("governance ips keyword by mac",
              gi2["total"] >= 1
              and all("548998" in (x["mac"] or "") for x in gi2["items"]),
              str(gi2.get("total")))
        r = client.get("/api/governance/ips?overdue_days=1&reg=no", headers=H)
        gi3 = r.json()
        check("governance overdue filter only offline",
              all(x["online"] is False and (x["offline_days"] or 0) >= 1
                  for x in gi3["items"]), str(gi3.get("total")))
        # 在线完善:PATCH 未登记设备主机名 → 变已登记
        unreg_ip = gi["items"][0]["ip"]
        unreg_sid = gi["items"][0]["subnet"]["id"]
        client.patch("/api/subnets/%d/ips/%s" % (unreg_sid, unreg_ip),
                     headers=H, json={"status": "registered",
                                      "hostname": "治理测试机"})
        r = client.get("/api/governance/ips?keyword=" + unreg_ip, headers=H)
        g4 = r.json()["items"][0]
        check("governance inline edit registers device",
              g4["registered"] is True
              and g4["record"]["hostname"] == "治理测试机",
              str(g4.get("record")))
        r = client.get("/api/governance/export?reg=no", headers=H)
        check("governance export csv",
              r.status_code == 200 and "首次发现" in r.text and "MAC" in r.text
              and "未登记" in r.text, str(r.status_code))

        # —— 安全回归:CSV 公式注入 / 报告 HTML 注入 / 登录锁定 ——
        # 用有 ARP 记录的 .11 做载体(导出与报告只含 ARP 设备)
        client.patch("/api/subnets/1/ips/192.168.1.11", headers=H,
                     json={"status": "registered",
                           "hostname": "=HYPERLINK(\"http://evil\",\"x\")",
                           "description": "+SUM(1,2)"})
        r = client.get("/api/subnets/1/export", headers=H)
        check("csv formula injection sanitized",
              "'=HYPERLINK" in r.text and "'+SUM" in r.text
              and "=HYPERLINK(\"http" not in r.text, "prefix-quote missing")
        r = client.get("/api/governance/export", headers=H)
        check("governance csv formula sanitized", "'=HYPERLINK" in r.text)
        client.patch("/api/subnets/1/ips/192.168.1.11", headers=H,
                     json={"status": "registered",
                           "hostname": "<script>alert(1)</script>"})
        r = client.post("/api/reports/generate?days=7", headers=H)
        rid2 = r.json()["id"]
        r = client.get("/api/reports/%d/export" % rid2, headers=H)
        check("report html escapes script",
              "<script>alert" not in r.text
              and "&lt;script&gt;alert" in r.text, "script not escaped")
        client.delete("/api/reports/%d" % rid2, headers=H)
        # 恢复被污染的测试数据
        client.patch("/api/subnets/1/ips/192.168.1.11", headers=H,
                     json={"status": "registered", "hostname": "打印机-301",
                           "description": ""})
        # 登录锁定:连错 5 次 → 第 6 次即使密码正确也锁
        from app.routers import auth as _auth
        _auth._login_fails.clear()
        for _ in range(5):
            client.post("/api/auth/login",
                        json={"username": "admin", "password": "wrong"})
        r = client.post("/api/auth/login",
                        json={"username": "admin", "password": "Admin@456"})
        check("login lockout after 5 fails", r.status_code == 423,
              str(r.status_code))
        _auth._login_fails.clear()  # 解锁,避免影响后续用例

        # —— 统一门户 SSO:票据换 token / 伪造票据拒绝 / 自动建用户 ——
        import jwt as _jwt
        _cfg_sso = load_config()
        _orig_sso = _cfg_sso.get("sso_secret")
        _sso = _orig_sso or "test-sso-secret"
        if not _orig_sso:       # 用例自备密钥:没配置门户登录的机器上也能验 SSO
            _cfg_sso["sso_secret"] = _sso
            save_config(_cfg_sso)
        good = _jwt.encode({"u": "portal-user"}, _sso, algorithm="HS256")
        r = client.post("/api/auth/sso", json={"ticket": good})
        sso = r.json()
        check("sso ticket -> token", r.status_code == 200 and sso.get("token")
              and sso.get("username") == "portal-user"
              and sso.get("must_change_password") is False, str(r.status_code))
        H2 = {"Authorization": "Bearer " + sso["token"]}
        r = client.get("/api/auth/me", headers=H2)
        check("sso token works on /me",
              r.status_code == 200 and r.json()["username"] == "portal-user")
        forged = _jwt.encode({"u": "evil"}, "wrong-secret", algorithm="HS256")
        r = client.post("/api/auth/sso", json={"ticket": forged})
        check("sso forged ticket rejected", r.status_code == 401)
        r = client.post("/api/auth/sso", json={"ticket": "not-a-jwt"})
        check("sso garbage ticket rejected", r.status_code == 401)
        if not _orig_sso:       # 还原:这台机器并没有配置门户登录
            _cfg_sso = load_config()
            _cfg_sso.pop("sso_secret", None)
            save_config(_cfg_sso)
            check("sso disabled when secret removed",
                  client.post("/api/auth/sso", json={"ticket": good}).status_code == 400)

        # —— 巡检报告:生成 / 查看 / 导出 / 配置 ——
        r = client.post("/api/reports/generate?days=7", headers=H)
        gen = r.json()
        check("report generate", r.status_code == 200 and gen["ok"] and gen["id"]
              and gen["summary"]["devices"] >= 3, str(gen)[:120])
        rid = gen["id"]
        r = client.get("/api/reports/%d" % rid, headers=H)
        rep = r.json()
        s = rep["content"]["summary"]
        check("report content structure",
              r.status_code == 200 and rep["title"].startswith("巡检报告")
              and all(k in s for k in ("devices", "rate", "new_devices",
                                       "gone_devices", "conflicts", "mac_changes",
                                       "port_events", "collect_ok"))
              and isinstance(rep["content"]["subnets"], list)
              and rep["content"]["period"]["start"], str(list(s)[:5]))
        r = client.get("/api/reports", headers=H)
        check("report list", any(x["id"] == rid for x in r.json()["items"]))
        r = client.get("/api/reports/%d/export" % rid, headers=H)
        check("report export html",
              r.status_code == 200 and "<html" in r.text.lower()
              and "巡检报告" in r.text and "各网段健康" in r.text)
        r = client.post("/api/reports/config", headers=H,
                        json={"enabled": True, "interval_days": 7, "keep": 12})
        check("report config save", r.status_code == 200
              and load_config()["report"]["interval_days"] == 7)
        r = client.post("/api/reports/config", headers=H,
                        json={"enabled": True, "interval_days": 99, "keep": 12})
        check("report config validation", r.status_code == 422)
        r = client.get("/api/reports/config", headers=H)
        check("report config read", r.json()["enabled"] is True)
        client.post("/api/reports/config", headers=H,
                    json={"enabled": False, "interval_days": 7, "keep": 12})
        r = client.delete("/api/reports/%d" % rid, headers=H)
        check("report delete", r.status_code == 200)
        r = client.get("/api/reports/%d" % rid, headers=H)
        check("report gone after delete", r.status_code == 404)

        # —— SQLite → 外部库全量数据迁移(copy_all_data) ——
        from sqlalchemy.pool import StaticPool as _SP
        from sqlalchemy import text as _txt
        from app.db import copy_all_data as _copy
        dst = create_engine("sqlite://", connect_args={"check_same_thread": False},
                            poolclass=_SP, future=True)
        dbmod.Base.metadata.create_all(dst)
        counts = _copy(dbmod.get_engine(), dst)
        check("migration copied all tables",
              counts.get("users", 0) >= 1 and counts.get("switches", 0) >= 1
              and counts.get("arp_entries", 0) >= 1
              and counts.get("ip_records", 0) >= 1, str(counts))
        with dst.connect() as c2:
            row = c2.execute(_txt(
                "SELECT username, must_change_password FROM users "
                "WHERE username='admin'")).first()
            n_arp = c2.execute(_txt(
                "SELECT COUNT(*) FROM arp_entries")).scalar()
        check("migration data integrity",
              row is not None and n_arp == counts["arp_entries"], str(row))
        # 目标非空 → 拒绝(防覆盖)
        try:
            _copy(dbmod.get_engine(), dst)
            check("migration refuses non-empty target", False, "no error")
        except RuntimeError as e:
            check("migration refuses non-empty target", "拒绝" in str(e), str(e)[:60])
        dst.dispose()
        # 迁移源必须是当前 SQLite 库(MySQL 迁 MySQL 拒绝)
        r = client.post("/api/setup/storage", headers=H, json={
            "type": "mysql", "host": "127.0.0.1", "user": "x",
            "password": "x", "database": "ipam", "migrate_data": True})
        # 无 MySQL 服务,连接失败;但应回退 SQLite 且业务接口仍可用
        r = client.get("/api/subnets", headers=H)
        check("storage fallback keeps sqlite working",
              r.status_code == 200, str(r.status_code))

        # —— 回归:删除带端口/MAC/LLDP 数据的交换机,子表应级联清空 ——
        with dbmod._state["session_factory"]() as sdb:
            _apply_details(sdb, sdb.query(_Switch).filter_by(name="SW-Core").one(), {
                "ports": [{"ifname": "GE1/0/1", "link": "up", "pvid": "10"}],
                "macs": [{"mac": "00000c112233", "vlan": "10",
                          "ifname": "GE1/0/1"}],
                "lldp": [{"ifname": "GE1/0/24", "neighbor_name": "SW-Up",
                          "neighbor_port": "GE1/0/1"}],
            }, datetime.now())
            sdb.commit()
        r = client.delete("/api/switches/%d" % swid, headers=H)
        check("delete switch with ports/macs/lldp", r.status_code == 200,
              r.text[:120])

        # —— 主机监控(tcping):导入 / 检测 / 去重 / 配置 ——
        import socket as _sock
        import threading as _th

        srv = _sock.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        live_port = srv.getsockname()[1]

        def _acceptor():
            while True:
                try:
                    c, _ = srv.accept()
                    c.close()
                except OSError:
                    return
        _th.Thread(target=_acceptor, daemon=True).start()

        csv_hosts = ("IP,端口,名称\n"
                     "127.0.0.1,%d,本机监听口(应在线)\n"
                     "127.0.0.1,59999,本机关闭口(应离线)\n"
                     "127.0.0.1,%d,重复行-更新名称\n"
                     "999.9.9.9,80,坏IP\n"
                     "127.0.0.1,abc,坏端口\n" % (live_port, live_port))
        r = client.post("/api/hosts/import", headers=H,
                        files={"file": ("hosts.csv", csv_hosts.encode("utf-8"),
                                        "text/csv")})
        im = r.json()
        check("hosts import counts",
              r.status_code == 200 and im["added"] == 2 and im["updated"] == 1
              and len(im["failed"]) == 2, str(im))
        r = client.get("/api/hosts/template", headers=H)
        check("hosts template", r.status_code == 200 and "端口" in r.text)
        r = client.post("/api/hosts/check", headers=H)
        chk = r.json()
        check("hosts tcping check runs", r.status_code == 200
              and chk["checked"] == 2 and chk["online"] == 1, str(chk))
        r = client.get("/api/hosts?status=up", headers=H)
        up = r.json()
        check("hosts online/offline verdict",
              up["total"] == 1 and up["items"][0]["port"] == live_port
              and up["items"][0]["online"] is True
              and up["items"][0]["last_seen_at"], str(up.get("total")))
        r = client.get("/api/hosts?status=down", headers=H)
        down = r.json()
        check("hosts down verdict",
              down["total"] == 1 and down["items"][0]["port"] == 59999,
              str(down.get("total")))
        # 单条增删改
        r = client.post("/api/hosts", headers=H,
                        json={"ip": "127.0.0.1", "port": 55001, "name": "手动加"})
        check("hosts add", r.status_code == 200)
        r = client.post("/api/hosts", headers=H,
                        json={"ip": "127.0.0.1", "port": 55001, "name": "dup"})
        check("hosts add duplicate rejected", r.status_code == 400)
        r = client.post("/api/hosts/config", headers=H,
                        json={"enabled": True, "interval_min": 10})
        check("hosts config save", r.status_code == 200
              and load_config()["hosts_check"]["interval_min"] == 10)
        r = client.post("/api/hosts/config", headers=H,
                        json={"enabled": True, "interval_min": 9999})
        check("hosts config validation", r.status_code == 422)
        client.post("/api/hosts/config", headers=H,
                    json={"enabled": False, "interval_min": 5})
        r = client.post("/api/hosts/clear", headers=H)
        check("hosts clear", r.status_code == 200 and r.json()["removed"] >= 3)
        srv.close()
        with dbmod._state["session_factory"]() as sdb:
            from app.models import ArpEntry, LldpNeighbor, MacRow, SwitchPort
            left = (sdb.query(SwitchPort).count(), sdb.query(MacRow).count(),
                    sdb.query(LldpNeighbor).count(),
                    sdb.query(ArpEntry).count(),
                    sdb.query(_Switch).count())
        check("cascade removed all child rows", left == (0, 0, 0, 0, 0),
              str(left))

        # —— LLDP 详细信息 + 网络拓扑(自建自清:两台独立交换机,数据全部虚构) ——
        import shutil
        import tempfile
        from pathlib import Path
        from sqlalchemy import inspect as _inspect
        from sqlalchemy import text as _t2
        from app.models import LldpNeighbor as _Lldp
        from app.routers.topology import classify as _classify

        def _mk_sw(name, ip, vendor):
            r = client.post("/api/switches", headers=H, json={
                "name": name, "ip": ip, "vendor": vendor,
                "username": "netops", "password": "Ssh@Pass1"})
            assert r.status_code in (200, 201), r.text[:120]
            return r.json()["id"]

        check("classify neighbor by caps / port id / mac count",
              _classify("Bridge,Router", "", 0) == ("switch", "caps")
              and _classify("Bridge,WLAN Access Point", "", 0) == ("ap", "caps")
              and _classify("Bridge,AP", "", 0) == ("ap", "caps")   # 已规范化入库的取值
              and _classify("Station", "Port 1", 3) == ("endpoint", "caps")
              and _classify("", "GigabitEthernet1/0/1", 0) == ("switch", "portid")
              and _classify("", "a0b1-c2d3-e4f5", 1) == ("endpoint", "portid")
              and _classify("", "", 3) == ("switch", "macs")
              and _classify("", "", 1) == ("unknown", ""), "")

        core_id = _mk_sw("Core-A", "10.255.10.11", "h3c")
        acc_id = _mk_sw("Acc-B", "10.255.10.12", "huawei")
        _sw3 = {   # Floor-Sw-3:带详细信息的完整记录(下面故意重复上报一次)
            "ifname": "GE1/0/3", "neighbor_name": "Floor-Sw-3",
            "neighbor_port": "GigabitEthernet1/0/1", "neighbor_chassis": "58a62b7c9a01",
            "neighbor_mgmt": "10.255.3.1", "neighbor_caps": "Bridge",
            "neighbor_desc": "H3C Comware Software, Version 5.20, Release 1108"}
        with dbmod._state["session_factory"]() as sdb:
            core, acc = sdb.get(_Switch, core_id), sdb.get(_Switch, acc_id)
            _apply_details(sdb, core, {
                "ports": [{"ifname": n, "link": "up", "pvid": ""} for n in (
                    "XGE1/0/1", "GE1/0/3", "GE1/0/5", "GE1/0/7", "GE1/0/9",
                    "GE1/0/11", "GE1/0/13", "GE1/0/17")],
                "macs": [
                    {"mac": "548998b63f1a", "vlan": "10", "ifname": "GE1/0/3"},
                    {"mac": "58a62b7c9a02", "vlan": "10", "ifname": "GE1/0/5"},
                    {"mac": "a0b1c2d300aa", "vlan": "10", "ifname": "GE1/0/5"},
                    {"mac": "a0b1c2d300bb", "vlan": "10", "ifname": "GE1/0/5"},
                    {"mac": "00000ca0b1c3", "vlan": "20", "ifname": "GE1/0/7"},
                    {"mac": "00000ca0ff0f", "vlan": "20", "ifname": "GE1/0/17"},
                ],
                "lldp": [
                    # 对端系统名与库里登记的名字不同,靠管理地址认出是已纳管的 Acc-B
                    {"ifname": "XGE1/0/1", "neighbor_name": "upstream-core",
                     "neighbor_port": "XGE1/0/2", "neighbor_chassis": "d8c46a1b0100",
                     "neighbor_mgmt": "10.255.10.12", "neighbor_caps": "Bridge,Router",
                     "neighbor_desc": "H3C Comware Software, Version 7.1.070"},
                    _sw3, dict(_sw3, neighbor_port="GigabitEthernet1/0/2"),  # 重复行
                    # 没报管理地址:靠 chassis MAC 在 ARP 表里找到
                    {"ifname": "GE1/0/5", "neighbor_name": "Floor-Sw-4",
                     "neighbor_port": "GigabitEthernet1/0/1",
                     "neighbor_chassis": "58a62b7c9a02",
                     "neighbor_mgmt": "", "neighbor_caps": ""},
                    # 没有系统名的终端:对端端口就是它自己的 MAC
                    {"ifname": "GE1/0/7", "neighbor_name": "0000-0ca0-b1c2",
                     "neighbor_port": "0000-0ca0-b1c2", "neighbor_chassis": "00000ca0b1c2"},
                    {"ifname": "GE1/0/9", "neighbor_name": "IP-Cam-301",
                     "neighbor_port": "Port 1", "neighbor_chassis": "58a62b7c9a10",
                     "neighbor_mgmt": "192.168.1.63", "neighbor_caps": "Station"},
                    # 不支持的厂商、同名多台:按 chassis 区分
                    {"ifname": "GE1/0/11", "neighbor_name": "Ruijie",
                     "neighbor_port": "Gi0/1", "neighbor_chassis": "d8c46a1b0011"},
                    # 升级前的数据:没有详细信息字段
                    {"ifname": "GE1/0/13", "neighbor_name": "Ruijie", "neighbor_port": "Gi0/2"},
                    # 自己看到自己(端口自环):不应画成连线
                    {"ifname": "GE1/0/15", "neighbor_name": "core-a",
                     "neighbor_port": "GE1/0/15"},
                    {"ifname": "GE1/0/17", "neighbor_name": "0000-0ca0-b1d0",
                     "neighbor_port": "0000-0ca0-b1d0", "neighbor_chassis": "00000ca0b1d0"},
                    # 没有系统名、OUI 也认不出的终端:只显示「终端 + MAC 后 4 位」
                    {"ifname": "GE1/0/19", "neighbor_name": "a0b1-c2d3-00aa",
                     "neighbor_port": "a0b1-c2d3-00aa", "neighbor_chassis": "a0b1c2d300aa"},
                ],
            }, datetime.now())
            _apply_details(sdb, acc, {
                "ports": [{"ifname": "Ten-GigabitEthernet1/0/2", "link": "up", "pvid": ""},
                          {"ifname": "GE1/0/24", "link": "up", "pvid": "10"}],
                "macs": [],
                "lldp": [
                    # 反方向:名字大小写不同、接口用全称 → 应与 Core-A 报的合并成一条
                    {"ifname": "Ten-GigabitEthernet1/0/2", "neighbor_name": "Core-a",
                     "neighbor_port": "XGE1/0/1", "neighbor_chassis": "d8c46a1b0101",
                     "neighbor_mgmt": "10.255.10.11", "neighbor_caps": "Bridge,Router"},
                    dict(_sw3, ifname="GE1/0/24", neighbor_port="GigabitEthernet1/0/48"),
                ],
            }, datetime.now())
            _apply_arp_upsert(sdb, core, [
                {"ip": "192.168.1.61", "mac": "a0b1c2d300aa", "vlan": "10",
                 "interface": "GE1/0/5"},
                {"ip": "192.168.1.62", "mac": "00000ca0b1c3", "vlan": "20",
                 "interface": "GE1/0/7"},
                {"ip": "192.168.1.65", "mac": "00000ca0ff0f", "vlan": "20",
                 "interface": "GE1/0/17"},
                {"ip": "192.168.1.64", "mac": "58a62b7c9a02", "vlan": "10",
                 "interface": "GE1/0/5"},
                # 同一 IP/MAC 出现在两台交换机的 ARP 表里:端口视图不应重复显示
                {"ip": "192.168.1.10", "mac": "548998b63f1a", "vlan": "10",
                 "interface": "GE1/0/3"},
            ], datetime.now())
            _apply_arp_upsert(sdb, acc, [
                {"ip": "192.168.1.10", "mac": "548998b63f1a", "vlan": "10",
                 "interface": "GE1/0/24"},
            ], datetime.now())
            sdb.commit()
            stored = {(x.ifname, x.neighbor_name): x for x in
                      sdb.query(_Lldp).filter(_Lldp.switch_id == core_id)}
        _up = stored[("XGE1/0/1", "upstream-core")]
        check("lldp detail fields stored",
              (_up.neighbor_mgmt, _up.neighbor_chassis, _up.neighbor_caps)
              == ("10.255.10.12", "d8c46a1b0100", "Bridge,Router")
              and len(stored) == 10, str(sorted(stored)))
        check("lldp rows without detail kept (data from before upgrade)",
              stored[("GE1/0/13", "Ruijie")].neighbor_mgmt is None
              and stored[("GE1/0/13", "Ruijie")].neighbor_chassis is None)
        check("lldp duplicate (port, neighbor) rows merged",
              sum(1 for (_p, n) in stored if n == "Floor-Sw-3") == 1, "")

        r = client.get("/api/switches/%d/ports" % core_id, headers=H)
        pv = {p["ifname"]: p for p in r.json()["ports"]}
        _m3 = pv["GE1/0/3"]["macs"]
        check("port view: same ip seen in two switches' arp shown once",
              r.status_code == 200 and len(_m3) == 1
              and _m3[0]["ips"] == [{"ip": "192.168.1.10", "online": True}], str(_m3))
        _nb = pv["XGE1/0/1"]["lldp"]
        check("port view: lldp neighbor carries detail",
              _nb == [{"name": "upstream-core", "port": "XGE1/0/2",
                       "chassis": "d8c46a1b0100", "mgmt": "10.255.10.12",
                       "caps": "Bridge,Router", "desc": "H3C Comware Software, Version 7.1.070",
                       "vendor_label": "新华三 / H3C"}], str(_nb))
        check("port view: lldp neighbor without detail still shown",
              pv["GE1/0/13"]["lldp"] == [{"name": "Ruijie", "port": "Gi0/2",
                                          "chassis": "", "mgmt": "", "caps": "",
                                          "desc": "", "vendor_label": ""}],
              str(pv["GE1/0/13"]["lldp"]))

        check("topology without token -> 401",
              client.get("/api/topology").status_code == 401)
        r = client.get("/api/topology", headers=H)
        topo = r.json()
        man = {m["id"]: m for m in topo["managed"]}
        unr = {n["key"]: n for n in topo["unmanaged"]}

        def _edge(src_id, dst_key):
            for e in topo["edges"]:
                if e["src"].get("id") == src_id and e["dst"].get("key") == dst_key:
                    return e
            return None

        def _mgedge(x, y):
            return next((e for e in topo["edges"]
                         if {e["src"].get("id"), e["dst"].get("id")} == {x, y}), None)

        check("topology managed switches",
              r.status_code == 200 and set(man) == {core_id, acc_id}
              and man[core_id]["name"] == "Core-A" and man[core_id]["lldp_count"] == 10
              and man[core_id]["ports_total"] == 8 and man[core_id]["mac_count"] == 6
              and man[acc_id]["lldp_count"] == 2, r.text[:200])
        link = _mgedge(core_id, acc_id) or {}
        check("topology merges two-way managed link (name + ip + ifname alias)",
              link.get("both_ways") is True
              and (link.get("src_port"), link.get("dst_port")) == ("XGE1/0/1", "XGE1/0/2")
              and link["src"]["type"] == "managed" and link["dst"]["type"] == "managed",
              str(link))
        f3 = unr.get("u:mac:58a62b7c9a01") or {}
        check("topology: neighbor seen by two switches, mgmt from lldp",
              (f3.get("mgmt"), f3.get("mgmt_source")) == ("10.255.3.1", "lldp")
              and (f3.get("vendor"), f3.get("vendor_supported")) == ("h3c", True)
              and (f3.get("kind"), f3.get("kind_source")) == ("switch", "caps")
              and [(s["switch_id"], s["ifname"]) for s in f3.get("seen_by", [])]
              == [(core_id, "GE1/0/3"), (acc_id, "GE1/0/24")]
              and f3.get("host_count") == 1
              and f3["hosts"][0]["ip"] == "192.168.1.10", str(f3))
        f4 = unr.get("u:mac:58a62b7c9a02") or {}
        check("topology: mgmt from arp by chassis mac, hosts behind the neighbor",
              (f4.get("mgmt"), f4.get("mgmt_source")) == ("192.168.1.64", "arp")
              and (f4.get("kind"), f4.get("kind_source")) == ("switch", "portid")
              and f4.get("host_count") == 1
              and [(h["ip"], h["mac"]) for h in f4.get("hosts", [])]
              == [("192.168.1.61", "a0b1c2d300aa")], str(f4))
        ep = unr.get("u:mac:00000ca0b1c2") or {}
        check("topology: mac-only endpoint, mgmt inferred from near mac + oui vendor",
              (ep.get("kind"), ep.get("kind_source")) == ("endpoint", "portid")
              and (ep.get("mgmt"), ep.get("mgmt_source")) == ("192.168.1.62", "inferred")
              and ep.get("vendor") == "cisco"
              and ep.get("display_name") == "思科 终端 b1c2", str(ep))
        far = unr.get("u:mac:00000ca0b1d0") or {}
        check("topology: mac too far from chassis is not inferred",
              far.get("mgmt") == "" and far.get("mgmt_source") == ""
              and far.get("display_name") == "思科 终端 b1d0", str(far))
        anon = unr.get("u:mac:a0b1c2d300aa") or {}
        check("topology: mac-only endpoint without known vendor",
              (anon.get("kind"), anon.get("kind_source")) == ("endpoint", "portid")
              and anon.get("display_name") == "终端 00aa", str(anon))
        cam = unr.get("u:mac:58a62b7c9a10") or {}
        check("topology: endpoint by caps carries no hosts",
              (cam.get("kind"), cam.get("kind_source")) == ("endpoint", "caps")
              and cam.get("mgmt") == "192.168.1.63"
              and cam.get("hosts") == [] and cam.get("host_count") == 0, str(cam))
        rj = unr.get("u:mac:d8c46a1b0011") or {}
        rj2 = unr.get("u:name:ruijie") or {}
        check("topology: unsupported vendor / duplicate sysnames told apart",
              rj.get("vendor") is None and rj.get("vendor_supported") is False
              and (rj.get("kind"), rj.get("kind_source")) == ("switch", "portid")
              and (rj.get("display_name"), rj2.get("display_name"))
              == ("Ruijie (0011)", "Ruijie") and rj2.get("chassis") == "",
              str((rj, rj2)))
        e3 = _edge(core_id, "u:mac:58a62b7c9a01") or {}
        e3b = _edge(acc_id, "u:mac:58a62b7c9a01") or {}
        e4 = _edge(core_id, "u:mac:58a62b7c9a02") or {}
        check("topology: edges carry both port labels",
              e4.get("src_port") == "GE1/0/5"
              and e4.get("dst_port") == "GigabitEthernet1/0/1"
              and e3.get("dst_port") == "GigabitEthernet1/0/1"
              and e3.get("dst", {}).get("type") == "unmanaged"
              and (e3b.get("src_port"), e3b.get("dst_port"))
              == ("GE1/0/24", "GigabitEthernet1/0/48"), str(topo["edges"]))
        check("topology counts",
              topo["counts"] == {"managed": 2, "unmanaged": 8, "unmanaged_switches": 4,
                                 "edges": 10, "hosts": 2}, str(topo["counts"]))

        r = client.delete("/api/switches/%d" % acc_id, headers=H)
        topo = client.get("/api/topology", headers=H).json()
        check("topology follows switch deletion",
              r.status_code == 200
              and [m["id"] for m in topo["managed"]] == [core_id]
              and all(acc_id not in (e["src"].get("id"), e["dst"].get("id"))
                      for e in topo["edges"])
              and len(topo["edges"]) == 9 and len(topo["unmanaged"]) == 9,
              str(topo["counts"]))
        client.delete("/api/switches/%d" % core_id, headers=H)
        topo = client.get("/api/topology", headers=H).json()
        check("topology empty after switches removed",
              topo["managed"] == [] and topo["unmanaged"] == []
              and topo["edges"] == [], str(topo["counts"]))

        # —— 存量库迁移:v1.15.0 之前的 lldp_neighbors(没有详细信息列)自动补列 ——
        mig_dir = tempfile.mkdtemp(prefix="ipam-mig-test-")
        old = create_engine("sqlite:///" + str(Path(mig_dir) / "old.db"), future=True)
        try:
            with old.begin() as oc:
                oc.execute(_t2(
                    "CREATE TABLE lldp_neighbors (id INTEGER NOT NULL, "
                    "switch_id INTEGER NOT NULL, ifname VARCHAR(64) NOT NULL, "
                    "neighbor_name VARCHAR(128) NOT NULL, neighbor_port VARCHAR(64), "
                    "updated_at DATETIME, PRIMARY KEY (id), "
                    "CONSTRAINT uq_lldp UNIQUE (switch_id, ifname, neighbor_name))"))
                oc.execute(_t2("INSERT INTO lldp_neighbors VALUES "
                               "(1, 1, 'GE1/0/1', 'Old-Nbr', 'GE1/0/2', NULL)"))
            dbmod._migrate_legacy(old)
            dbmod._migrate_legacy(old)            # 重复执行无副作用
            dbmod.Base.metadata.create_all(old)   # create_all 不会给已有表加列
            with sessionmaker(bind=old, future=True)() as odb:
                got = odb.query(_Lldp).all()
            cols = {c["name"] for c in _inspect(old).get_columns("lldp_neighbors")}
            check("legacy lldp_neighbors gains detail columns",
                  {"neighbor_chassis", "neighbor_mgmt", "neighbor_caps", "neighbor_desc"}
                  <= cols and len(got) == 1 and got[0].neighbor_name == "Old-Nbr"
                  and got[0].neighbor_mgmt is None, str(sorted(cols)))
        finally:
            old.dispose()
            shutil.rmtree(mig_dir, ignore_errors=True)

        # —— 备份与恢复(隔离:临时 DB 文件/临时备份目录/配置快照,不碰真实文件) ——
        import io
        import json
        import sqlite3
        import tempfile
        import zipfile as _zf
        from pathlib import Path
        from app import backup as bk
        import app.db as _dbmod

        cfg_text = None
        try:
            cfg_text = _dbmod.APP_DIR.joinpath("config.json").read_text(
                encoding="utf-8")
        except Exception:
            pass
        tmpdir = tempfile.mkdtemp(prefix="ipam-bk-test-")
        tmp_db = Path(tmpdir) / "restored.db"
        orig_db_file, orig_bdir = bk.DB_FILE, bk.BACKUP_DIR
        orig_reinit = _dbmod.reinit_sqlite_engine
        orig_dispose = _dbmod.dispose_engine
        bk.DB_FILE, bk.BACKUP_DIR = tmp_db, Path(tmpdir)
        _dbmod.reinit_sqlite_engine = lambda: None
        _dbmod.dispose_engine = lambda: None  # 内存库的连接一关数据就没了,只测业务逻辑
        try:
            with dbmod._state["session_factory"]() as sdb:
                zbytes = bk.build_backup_zip(sdb)
            zf = _zf.ZipFile(io.BytesIO(zbytes))
            check("backup zip structure",
                  set(zf.namelist()) == bk._ZIP_ENTRIES
                  and zf.read("ipam.db").startswith(b"SQLite format 3\x00"),
                  str(sorted(zf.namelist())))
            mf = json.loads(zf.read("manifest.json").decode("utf-8"))
            check("backup manifest counts",
                  mf["app"] == "nebula-ipam" and mf["counts"]["switches"] >= 0,
                  str(mf))
            # 坏包拒绝:非 zip / 缺条目 / manifest 不符
            r = client.post("/api/backup/restore", headers=H,
                            files={"file": ("x.zip", b"not-a-zip", "application/zip")})
            check("restore rejects non-zip", r.status_code == 400)
            bad = io.BytesIO()
            with _zf.ZipFile(bad, "w") as z2:
                z2.writestr("ipam.db", b"garbage")
            r = client.post("/api/backup/restore", headers=H,
                            files={"file": ("x.zip", bad.getvalue(), "application/zip")})
            check("restore rejects incomplete zip", r.status_code == 400)
            # 导出 → 破坏当前库(删掉子网) → 恢复 → 校验快照内容回到导出时点
            sub_before = client.get("/api/subnets", headers=H).json()["items"]
            r = client.get("/api/backup/export", headers=H)
            check("backup export endpoint", r.status_code == 200
                  and r.content[:2] == b"PK", str(r.status_code))
            for sn in sub_before:
                client.delete("/api/subnets/%d" % sn["id"], headers=H)
            sub_mid = client.get("/api/subnets", headers=H).json()["items"]
            check("subnets deleted before restore", len(sub_mid) == 0)
            res = bk.restore_backup_bytes(zbytes)
            conn2 = sqlite3.connect(str(tmp_db))
            n = conn2.execute("SELECT COUNT(*) FROM subnets").fetchone()[0]
            conn2.close()
            check("restore round-trip content", n == len(sub_before)
                  and res["ok"], str((n, len(sub_before))))
            # 二次恢复:目标文件已存在 → 应生成 pre-restore 快照
            res2 = bk.restore_backup_bytes(zbytes)
            snaps = list((Path(tmpdir)).glob("pre-restore-*.zip"))
            check("restore keeps pre-restore snapshot",
                  res2["ok"] and res2["pre_restore"] and len(snaps) == 1,
                  str((res2.get("pre_restore"), len(snaps))))
            # 自动备份配置
            r = client.post("/api/backup/config", headers=H,
                            json={"enabled": True, "interval_hours": 12, "keep": 5})
            check("backup config save", r.status_code == 200
                  and load_config()["backup"]["interval_hours"] == 12)
            r = client.post("/api/backup/config", headers=H,
                            json={"enabled": True, "interval_hours": 12, "keep": 99})
            check("backup config validation", r.status_code == 422)
            r = client.get("/api/backup/config", headers=H)
            check("backup config read", r.json()["enabled"] is True
                  and r.json()["keep"] == 5)
            client.post("/api/backup/config", headers=H,
                        json={"enabled": False, "interval_hours": 24, "keep": 7})
        finally:
            bk.DB_FILE, bk.BACKUP_DIR = orig_db_file, orig_bdir
            _dbmod.reinit_sqlite_engine = orig_reinit
            _dbmod.dispose_engine = orig_dispose
            if cfg_text is not None:
                _dbmod.APP_DIR.joinpath("config.json").write_text(
                    cfg_text, encoding="utf-8")
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)

    _cfg = load_config()
    _cfg["storage_chosen"] = orig_chosen
    save_config(_cfg)

    print()
    if failures:
        print("FAILED:", len(failures), failures)
        sys.exit(1)
    print("OFFLINE E2E TESTS PASSED")


if __name__ == "__main__":
    run()

