# -*- coding: utf-8 -*-
"""权限（RBAC）、操作审计、子网批量操作与 CSV 预览、单点登录默认角色的回归测试。

运行：python test_rbac.py（全程在临时目录的 SQLite 库里，不碰正式的配置与数据）
网段、主机名、口令都是虚构样例。
"""
import gc
import json
import sys
import tempfile
import time
from pathlib import Path

import jwt as pyjwt
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import backup as bkmod
from app import db as dbmod
from app import settings
from app.main import app
from app.models import AuditLog, IpRecord, Subnet, User
from app.security import hash_password

ADMIN_PW = "Rbac@Admin456"                      # 虚构口令
OPER_PW, VIEW_PW = "Rbac@Oper123", "Rbac@View123"
SSO_SECRET = "demo-sso-secret-not-a-real-one"
RESULTS = []


def check(name, cond, extra=""):
    ok = bool(cond)
    RESULTS.append(ok)
    print(("  [通过] " if ok else "  [失败] ") + name +
          (("  " + str(extra)[:220]) if (extra and not ok) else ""))
    return ok


def forbidden(client, method, path, token, **kw):
    """发一个写请求，返回 (状态码, 错误码)。"""
    r = client.request(method, path, headers={"Authorization": "Bearer " + token}, **kw)
    return r.status_code, r.json().get("code")


def main():
    with tempfile.TemporaryDirectory(prefix="ipam_rbac_test_") as d:
        base = Path(d)
        saved = (dbmod.DATA_DIR, dbmod.SQLITE_FILE, bkmod.DB_FILE, bkmod.BACKUP_DIR,
                 settings.CONFIG_FILE)
        try:
            dbmod.DATA_DIR = base / "data"
            dbmod.DATA_DIR.mkdir()
            dbmod.SQLITE_FILE = dbmod.DATA_DIR / "ipam.db"
            bkmod.DB_FILE = dbmod.SQLITE_FILE
            bkmod.BACKUP_DIR = base / "backups"
            settings.CONFIG_FILE = base / "config.json"
            settings.CONFIG_FILE.write_text(json.dumps({"storage": {"type": "sqlite"}}),
                                            encoding="utf-8")
            run(base)
        finally:
            dbmod.dispose_engine()
            gc.collect()
            dbmod._state.update(engine=None, session_factory=None, ready=False)
            (dbmod.DATA_DIR, dbmod.SQLITE_FILE, bkmod.DB_FILE, bkmod.BACKUP_DIR,
             settings.CONFIG_FILE) = saved
    failed = RESULTS.count(False)
    print()
    if failed:
        print("FAILED: %d 项" % failed)
        return 1
    print("RBAC TESTS PASSED (%d 项)" % len(RESULTS))
    return 0


def run(base):
    with TestClient(app) as client:
        session = dbmod.get_session_factory()

        def add_user(name, pw, role):
            with session() as s:
                if not s.query(User).filter(User.username == name).first():
                    s.add(User(username=name, password_hash=hash_password(pw),
                               must_change_password=False, display_name=name, role=role))
                    s.commit()
                return s.query(User).filter(User.username == name).first().id

        def login(name, pw):
            return client.post("/api/auth/login", json={"username": name, "password": pw})

        def hdr(tok):
            return {"Authorization": "Bearer " + tok}

        def audit(action="", q=""):
            path = "/api/audit?size=200" + ("&action=" + action if action else "") + ("&q=" + q if q else "")
            r = client.get(path, headers=hdr(tok_admin))
            if "items" not in r.json():
                print("     [审计接口返回异常]", r.status_code, r.text[:300])
            return r.json().get("items", [])

        # ---------------- 准备：管理员 + 操作员 + 只读 ----------------
        print("[1] 角色与登录")
        t0 = login("admin", "Admin@123").json()["token"]
        client.post("/api/auth/change-password", headers=hdr(t0),
                    json={"old_password": "Admin@123", "new_password": ADMIN_PW})
        client.post("/api/setup/storage", headers=hdr(t0), json={"type": "sqlite"})
        tok_admin = login("admin", ADMIN_PW).json()["token"]
        id_admin = add_user("admin", ADMIN_PW, "admin")
        id_oper = add_user("rbac-operator", OPER_PW, "operator")
        id_view = add_user("rbac-viewer", VIEW_PW, "viewer")
        r = login("admin", ADMIN_PW).json()
        check("登录：返回角色", r.get("role") == "admin", r)
        r = login("rbac-operator", OPER_PW).json()
        tok_oper = r["token"]
        check("登录：操作员的角色是 operator", r.get("role") == "operator", r)
        r = login("rbac-viewer", VIEW_PW).json()
        tok_view = r["token"]
        check("登录：只读用户的角色是 viewer", r.get("role") == "viewer", r)
        me = client.get("/api/auth/me", headers=hdr(tok_view)).json()
        check("/api/auth/me 带角色", me.get("role") == "viewer", me)
        users = client.get("/api/users", headers=hdr(tok_admin)).json()["items"]
        check("用户列表：三个账号及角色", len(users) == 3
              and {u["username"]: u["role"] for u in users} == {
                  "admin": "admin", "rbac-operator": "operator", "rbac-viewer": "viewer"}, users)

        # ---------------- 操作员 ----------------
        print("[2] 操作员：能做业务写操作，进不了系统级功能")
        r = client.post("/api/subnets", headers=hdr(tok_oper),
                        json={"name": "rbac-op-seg", "cidr": "172.16.240.0/24"})
        check("操作员：可以添加子网", r.status_code == 200 and r.json().get("id"), r.text[:120])
        id_op_seg = r.json()["id"]
        r = client.post("/api/hosts", headers=hdr(tok_oper),
                        json={"ip": "172.16.240.33", "port": 61000, "name": "demo-host-oper"})
        check("操作员：可以添加监控主机", r.status_code == 200, r.text[:120])
        sys_only = [
            ("GET", "/api/upgrade/info", {}), ("GET", "/api/upgrade/history", {}),
            ("GET", "/api/backup/list", {}), ("GET", "/api/audit", {}), ("GET", "/api/users", {}),
            ("POST", "/api/backup/config", {"json": {"enabled": False, "interval_hours": 24, "keep": 7}}),
            ("POST", "/api/setup/scheduler", {"json": {"enabled": False, "interval_min": 30}}),
            ("POST", "/api/fields", {"json": {"label": "演示字段"}}),
            ("POST", "/api/hosts/config", {"json": {"enabled": False, "interval_min": 5}}),
            ("POST", "/api/reports/config", {"json": {"enabled": False, "interval_min": 1440}}),
            ("PUT", "/api/users/%d/role" % id_view, {"json": {"role": "viewer"}}),
            ("POST", "/api/setup/storage", {"json": {"type": "sqlite"}}),
        ]
        res = [forbidden(client, m, p, tok_oper, **kw) for m, p, kw in sys_only]
        check("操作员：升级 / 备份 / 审计 / 用户 / 系统设置 一律 403",
              all(x == (403, "FORBIDDEN") for x in res), list(zip([p for _, p, _ in sys_only], res)))
        check("操作员：被拒的操作没有留下副作用（没有新增字段）",
              len(client.get("/api/fields", headers=hdr(tok_admin)).json()["items"]) == 4)

        # ---------------- 只读用户 ----------------
        print("[3] 只读用户：只能看")
        ok_reads = [client.get(p, headers=hdr(tok_view)).status_code
                    for p in ("/api/subnets", "/api/subnets/tree", "/api/subnets/%d/grid" % id_op_seg,
                              "/api/stats", "/api/topology")]
        check("只读：查询接口正常", ok_reads == [200] * 5, ok_reads)
        # 请求体都给全：要的是「被权限挡下」（403），不是参数校验不过（422）
        writes = [
            ("POST", "/api/subnets", {"json": {"name": "x", "cidr": "172.16.239.0/24"}}),
            ("PUT", "/api/subnets/%d" % id_op_seg, {"json": {"name": "x", "cidr": "172.16.240.0/24"}}),
            ("DELETE", "/api/subnets/%d" % id_op_seg, {}),
            ("PATCH", "/api/subnets/%d/ips/172.16.240.5" % id_op_seg, {"json": {"hostname": "x"}}),
            ("POST", "/api/subnets/%d/ips/bulk" % id_op_seg, {"json": {"action": "register", "ips": ["172.16.240.6"]}}),
            ("POST", "/api/subnets/import", {"files": {"file": ("a.csv", b"IP\n172.16.240.7\n", "text/csv")}}),
            ("POST", "/api/switches", {"json": {"name": "LAB-SW99", "ip": "172.16.99.99", "vendor": "h3c",
                                                "username": "demo", "password": "demo-pass"}}),
            ("POST", "/api/switches/test", {"json": {"vendor": "h3c", "ip": "172.16.99.98",
                                                     "username": "demo", "password": "demo-pass"}}),
            ("POST", "/api/switches/1/collect", {}),
            ("PUT", "/api/switches/1/ports/note", {"json": {"port": "GE1/0/1", "note": "x"}}),
            ("DELETE", "/api/switches/1", {}),
            ("POST", "/api/stats/mac-changes/1/confirm", {}),
            ("POST", "/api/hosts", {"json": {"ip": "172.16.240.34", "port": 80}}),
            ("PUT", "/api/hosts/1", {"json": {"ip": "172.16.240.34", "port": 80}}),
            ("DELETE", "/api/hosts/1", {}),
            ("POST", "/api/hosts/check", {}),
            ("POST", "/api/hosts/clear", {}),
            ("POST", "/api/reports/generate", {}),
            ("DELETE", "/api/reports/1", {}),
        ]
        res = [forbidden(client, m, p, tok_view, **kw) for m, p, kw in writes]
        check("只读：所有写接口 403（含 v1.16.0 漏掉的「确认改 IP」）",
              all(x == (403, "FORBIDDEN") for x in res),
              [(p, x) for (m, p, kw), x in zip(writes, res) if x != (403, "FORBIDDEN")])
        check("只读：被拒的写入没有生效（没有多出交换机 / 主机 / 子网）",
              len(client.get("/api/subnets", headers=hdr(tok_view)).json()["items"]) == 1
              and len(client.get("/api/hosts", headers=hdr(tok_admin)).json().get("items", [])) == 1
              and client.get("/api/switches", headers=hdr(tok_admin)).json()["items"] == [])
        r = client.post("/api/auth/change-password", headers=hdr(tok_view),
                        json={"old_password": VIEW_PW, "new_password": "Rbac@View456"})
        ok1 = r.status_code == 200
        client.post("/api/auth/change-password", headers=hdr(tok_view),
                    json={"old_password": "Rbac@View456", "new_password": VIEW_PW})
        check("只读：可以改自己的密码", ok1, r.text[:120])

        # ---------------- 用户角色管理 ----------------
        print("[4] 用户角色管理")
        r = client.put("/api/users/%d/role" % id_view, headers=hdr(tok_admin), json={"role": "operator"})
        check("管理员：调整角色", r.status_code == 200 and r.json()["user"]["role"] == "operator", r.text[:120])
        check("角色调整立即生效，不用重新登录：同一个令牌现在能写",
              client.post("/api/subnets", headers=hdr(tok_view),
                          json={"name": "rbac-promoted", "cidr": "172.16.241.0/24"}).status_code == 200)
        client.put("/api/users/%d/role" % id_view, headers=hdr(tok_admin), json={"role": "viewer"})
        check("调回只读后同一个令牌立刻不能写",
              forbidden(client, "POST", "/api/subnets", tok_view,
                        json={"name": "x", "cidr": "172.16.239.0/24"}) == (403, "FORBIDDEN"))
        r = client.put("/api/users/%d/role" % id_view, headers=hdr(tok_admin), json={"role": "boss"})
        check("角色名不合法 → 400", r.status_code == 400 and r.json()["code"] == "BAD_ROLE")
        r = client.put("/api/users/999999/role", headers=hdr(tok_admin), json={"role": "viewer"})
        check("用户不存在 → 404", r.status_code == 404)
        r = client.put("/api/users/%d/role" % id_admin, headers=hdr(tok_admin), json={"role": "viewer"})
        check("不能降级最后一个管理员 → 409", r.status_code == 409 and r.json()["code"] == "LAST_ADMIN", r.text[:120])
        client.put("/api/users/%d/role" % id_oper, headers=hdr(tok_admin), json={"role": "admin"})
        tok_admin2 = login("rbac-operator", OPER_PW).json()["token"]
        r = client.put("/api/users/%d/role" % id_admin, headers=hdr(tok_admin2), json={"role": "operator"})
        check("有两个管理员后可以降级其中一个", r.status_code == 200, r.text[:120])
        check("被降级的账号：手里的旧令牌立刻失去管理员权限",
              client.get("/api/audit", headers=hdr(tok_admin)).status_code == 403
              and forbidden(client, "PUT", "/api/users/%d/role" % id_admin, tok_admin,
                            json={"role": "admin"}) == (403, "FORBIDDEN"))
        client.put("/api/users/%d/role" % id_admin, headers=hdr(tok_admin2), json={"role": "admin"})
        client.put("/api/users/%d/role" % id_oper, headers=hdr(tok_admin), json={"role": "operator"})
        check("重新提回管理员后，旧令牌重新拥有管理员权限",
              client.get("/api/audit?size=1", headers=hdr(tok_admin)).status_code == 200)
        rows = audit("user.role")
        hit = next((x for x in rows if x["target"] == "rbac-viewer"
                    and json.loads(x["detail"]) == {"from": "viewer", "to": "operator"}), None)
        check("审计：角色调整逐条记录（谁改了谁、从什么改成什么）", len(rows) >= 4 and hit
              and hit["username"] == "admin" and hit["role"] == "admin" and hit["ip"] == "testclient", rows[:2])

        # ---------------- 操作审计 ----------------
        print("[5] 操作审计")
        rows = audit("login")
        check("审计：登录记录（账号、角色、来源地址）",
              any(x["username"] == "rbac-operator" and x["role"] == "operator" and x["ip"] == "testclient" for x in rows)
              and any(x["username"] == "rbac-viewer" and x["role"] == "viewer" for x in rows), rows[:3])
        rows = audit("subnet.create")
        check("审计：添加子网记录（操作员发起的那条带来源地址与详情）",
              any(x["username"] == "rbac-operator" and x["target"] == "172.16.240.0/24"
                  and x["ip"] == "testclient" and json.loads(x["detail"]) == {"name": "rbac-op-seg"} for x in rows), rows[:3])
        sid_new = client.post("/api/subnets", headers=hdr(tok_admin),
                              json={"name": "rbac-edit-me", "cidr": "172.16.242.0/24"}).json()["id"]
        client.put("/api/subnets/%d" % sid_new, headers=hdr(tok_admin),
                   json={"name": "rbac-edited", "cidr": "172.16.242.0/24"})
        client.delete("/api/subnets/%d" % sid_new, headers=hdr(tok_admin))
        check("审计：子网的添加 / 修改 / 删除都有记录",
              bool(audit("subnet.create")) and bool(audit("subnet.update")) and bool(audit("subnet.delete")))
        rows = audit(q="rbac-viewer")
        check("审计：关键词筛选", rows and all("rbac-viewer" in (x["username"] + x["target"] + x["detail"]) for x in rows))
        page = client.get("/api/audit?size=2&page=1", headers=hdr(tok_admin)).json()
        check("审计：分页", len(page["items"]) == 2 and page["total"] > 2)
        cfg = {"enabled": True, "interval_hours": 12, "keep": 3}
        client.post("/api/backup/config", headers=hdr(tok_admin), json=cfg)
        check("审计：自动备份设置变更有记录", bool(audit("backup.config"))
              and json.loads(audit("backup.config")[0]["detail"])["enabled"] is True)
        client.post("/api/setup/scheduler", headers=hdr(tok_admin),
                    json={"enabled": False, "interval_min": 30, "collect_on_start": False})
        check("审计：定时采集设置变更", bool(audit("setup.scheduler")))

        # ---------------- 批量操作 ----------------
        print("[6] 子网批量操作")
        bulk_sid = client.post("/api/subnets", headers=hdr(tok_oper),
                               json={"name": "rbac-bulk-seg", "cidr": "172.16.243.0/24"}).json()["id"]

        def bulk(tok, action, ips, **extra):
            return client.post("/api/subnets/%d/ips/bulk" % bulk_sid, headers=hdr(tok),
                               json=dict(action=action, ips=ips, **extra))

        def cell(ip):
            grid = client.get("/api/subnets/%d/grid" % bulk_sid, headers=hdr(tok_admin)).json()
            return next(c for b in grid["blocks"] for c in b["cells"] if c["ip"] == ip)

        r = bulk(tok_oper, "register", ["172.16.243.5", "172.16.243.6", "not-an-ip", "10.9.9.9",
                                        "172.16.243.5", "172.16.243.0", "172.16.243.255"],
                 hostname="demo-bulk-host", description="批量登记演示")
        d = r.json()
        check("批量登记：合法的登记上，重复的只算一次", r.status_code == 200 and d["ok"] == 2 and d["count"] == 2, d)
        check("批量登记：逐条给出失败原因",
              sorted((x["ip"], x["reason"]) for x in d["failed"]) == sorted([
                  ("not-an-ip", "IP 格式不正确"), ("10.9.9.9", "不在本子网内"),
                  ("172.16.243.0", "网络/广播地址不可登记"), ("172.16.243.255", "网络/广播地址不可登记")]), d["failed"])
        c5, c6 = cell("172.16.243.5"), cell("172.16.243.6")
        check("批量登记：网格里显示已登记，带上主机名与描述",
              c5["status"] == c6["status"] == "registered" and c5["record"]["hostname"] == "demo-bulk-host"
              and c6["record"]["description"] == "批量登记演示", (c5, c6))
        r = bulk(tok_oper, "reserve", ["172.16.243.5", "172.16.243.7"])
        check("批量保留：已有的改成保留，没有的新建", r.json()["ok"] == 2
              and cell("172.16.243.5")["status"] == "reserved" and cell("172.16.243.7")["status"] == "reserved")
        check("批量操作：留空的可选字段不覆盖已有值", cell("172.16.243.5")["record"]["hostname"] == "demo-bulk-host")
        r = bulk(tok_oper, "free", ["172.16.243.6", "172.16.243.9"])
        check("批量释放：登记信息删除，地址恢复空闲；本来就没有的不算失败",
              r.json()["ok"] == 1 and cell("172.16.243.6")["status"] == "free", r.json())
        r = bulk(tok_oper, "explode", ["172.16.243.8"])
        check("批量操作：不支持的动作 → 400", r.status_code == 400 and r.json()["code"] == "BAD_ACTION")
        r = bulk(tok_oper, "register", [])
        check("批量操作：空列表 → 422", r.status_code == 422)
        r = bulk(tok_oper, "register", ["172.16.243.8"] * 501)
        check("批量操作：超过 500 个 → 422", r.status_code == 422)
        r = client.post("/api/subnets/999999/ips/bulk", headers=hdr(tok_oper),
                        json={"action": "register", "ips": ["172.16.243.8"]})
        check("批量操作：子网不存在 → 404", r.status_code == 404)
        rows = audit("subnet.bulk_ips")
        check("审计：批量操作有记录", rows and rows[0]["username"] == "rbac-operator"
              and json.loads(rows[0]["detail"])["action"] == "free", rows[:1])

        # ---------------- CSV 预览与导入 ----------------
        print("[7] CSV 导入预览")
        csv_bytes = ("IP,主机名,描述,状态\r\n"
                     "172.16.243.10,demo-csv-a,导入演示甲,已登记\r\n"
                     "172.16.243.5,demo-csv-five,,已保留\r\n"
                     "bad-ip,谁\r\n"
                     "10.8.8.8,外面来的\r\n").encode("utf-8-sig")

        def imp(preview):
            return client.post("/api/subnets/import%s" % ("?preview=true" if preview else ""),
                               headers=hdr(tok_oper), files={"file": ("demo.csv", csv_bytes, "text/csv")})

        def records(ip=None):
            with session() as s:
                q = s.query(IpRecord).filter(IpRecord.subnet_id == bulk_sid)
                if ip:
                    q = q.filter(IpRecord.ip == ip)
                return [(x.ip, x.status, x.hostname) for x in q.all()]

        before = records()
        r = imp(True)
        d = r.json()
        check("预览：新增 / 更新 / 失败各是多少", r.status_code == 200 and d["preview"] is True
              and d["create"] == 1 and d["update"] == 1 and d["ok"] == 2 and len(d["failed"]) == 2
              and d["items"][0]["action"] == "create" and d["items"][1]["status"] == "reserved", d)
        check("预览：没有写库", records() == before, (records(), before))
        n_imp = len(audit("subnet.import_csv"))
        check("预览：不记审计", n_imp == 0)
        r = imp(False)
        d = r.json()
        check("导入：按预览的结果写入", r.status_code == 200 and d["ok"] == 2 and len(d["failed"]) == 2, d)
        check("导入：新地址登记、旧地址改成保留且主机名更新",
              ("172.16.243.10", "registered", "demo-csv-a") in records()
              and ("172.16.243.5", "reserved", "demo-csv-five") in records(), records())
        check("审计：导入有记录", len(audit("subnet.import_csv")) == n_imp + 1)

        # ---------------- 恢复备份后迁移仍然生效 ----------------
        print("[8] 恢复备份后的数据库结构")
        with session() as s:
            data = bkmod.build_backup_zip(s)
        bkmod.restore_backup_bytes(data)
        with dbmod.get_engine().connect() as conn:
            n_mig = conn.execute(text("SELECT COUNT(*) FROM schema_migrations")).scalar()
            has_role = "role" in {r[1] for r in conn.execute(text("PRAGMA table_info(users)"))}
        check("恢复备份：迁移记录与 role 列都在", n_mig == 2 and has_role, (n_mig, has_role))
        r = client.get("/api/users", headers=hdr(tok_admin))
        check("恢复备份：接口照常可用", r.status_code == 200 and len(r.json()["items"]) == 3, r.text[:120])

        # ---------------- 单点登录 ----------------
        print("[9] 单点登录的新账号默认只读")

        def set_sso(secret):
            cfg = json.loads(settings.CONFIG_FILE.read_text(encoding="utf-8"))
            if secret:
                cfg["sso_secret"] = secret
            else:
                cfg.pop("sso_secret", None)
            settings.CONFIG_FILE.write_text(json.dumps(cfg), encoding="utf-8")

        set_sso(SSO_SECRET)
        ticket = pyjwt.encode({"u": "rbac-sso-user", "exp": int(time.time()) + 120}, SSO_SECRET, algorithm="HS256")
        r = client.post("/api/auth/sso", json={"ticket": ticket})
        d = r.json()
        check("单点登录：自动建账号，角色是只读", r.status_code == 200 and d["role"] == "viewer", d)
        tok_sso = d["token"]
        check("单点登录：只读账号能看不能写",
              client.get("/api/subnets", headers=hdr(tok_sso)).status_code == 200
              and forbidden(client, "POST", "/api/subnets", tok_sso,
                            json={"name": "x", "cidr": "172.16.239.0/24"}) == (403, "FORBIDDEN"))
        check("审计：单点登录有记录", any(x["username"] == "rbac-sso-user" for x in audit("login.sso")))
        old = pyjwt.encode({"u": "rbac-sso-user", "exp": int(time.time()) - 60}, SSO_SECRET, algorithm="HS256")
        r = client.post("/api/auth/sso", json={"ticket": old})
        check("单点登录：过期票据 → 401", r.status_code == 401 and r.json()["code"] == "BAD_TICKET")
        r = client.post("/api/auth/sso", json={"ticket": pyjwt.encode({"u": "x"}, "wrong-secret", algorithm="HS256")})
        check("单点登录：签名不对 → 401", r.status_code == 401)
        set_sso("")
        r = client.post("/api/auth/sso", json={"ticket": ticket})
        check("单点登录：没配置 sso_secret → 400", r.status_code == 400 and r.json()["code"] == "SSO_DISABLED")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
