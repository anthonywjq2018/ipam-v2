# -*- coding: utf-8 -*-
"""备份恢复 · 真实文件库回归测试。

运行：python test_restore_file.py（全程在临时目录内，不碰 config.json 与 data/ipam.db）

test_offline.py 用的是内存库，并把"重建引擎"换成了空操作，不经过
"替换数据库文件"这一步——Windows 上恢复必然失败的问题（数据库文件被连接
占用 → 拒绝访问）因此被漏掉。本测试在临时目录里用真实的 SQLite 文件，
经由真实接口跑完整流程。
"""
import gc
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PASSED = []
FAILS = []


def check(name, cond, extra=""):
    ok = bool(cond)
    print(("  PASS  " if ok else "  FAIL  ") + name + ((" " + str(extra)[:160]) if extra else ""))
    (PASSED if ok else FAILS).append(name)
    return ok


def run(tmp: Path):
    from fastapi.testclient import TestClient
    from app.main import app
    from app import backup as bkmod

    data_dir = tmp / "data"
    with TestClient(app) as client:
        st = client.get("/api/setup/status").json()
        check("fresh file db ready", st["database_ready"] and st["admin_exists"], str(st)[:120])

        tok = client.post("/api/auth/login",
                          json={"username": "admin", "password": "Admin@123"}).json()["token"]
        H = {"Authorization": "Bearer " + tok}
        client.post("/api/auth/change-password", headers=H,
                    json={"old_password": "Admin@123", "new_password": "Admin@456"})
        r = client.post("/api/setup/storage", json={"type": "sqlite"}, headers=H)
        check("choose sqlite storage", r.status_code == 200, r.text[:80])

        def subnets():
            return client.get("/api/subnets", headers=H).json()["items"]

        def restore(payload, fname="backup.zip"):
            return client.post("/api/backup/restore", headers=H,
                               files={"file": (fname, payload, "application/zip")})

        # —— 登记数据，并做成"旧版本备份"：去掉新版本才有的表 ——
        r = client.post("/api/subnets", headers=H,
                        json={"name": "old-seg", "cidr": "192.168.50.0/24"})
        check("create subnet", r.status_code in (200, 201), r.text[:80])
        client.patch("/api/subnets/1/ips/192.168.50.10", headers=H,
                     json={"status": "registered", "hostname": "file-restore-host"})
        con = sqlite3.connect(str(bkmod.DB_FILE))
        con.execute("DROP TABLE mon_hosts")     # 主机监控表（新版本才有）
        con.commit()
        con.close()

        backup = client.get("/api/backup/export", headers=H).content
        with zipfile.ZipFile(io.BytesIO(backup)) as z:
            names = set(z.namelist())
        check("backup exported from file db",
              backup[:2] == b"PK" and names == bkmod._ZIP_ENTRIES, str(sorted(names)))

        client.delete("/api/subnets/1", headers=H)
        check("subnet deleted before restore", subnets() == [])

        # —— 核心：真实文件库上的恢复（Windows 上曾在此处报 拒绝访问）——
        r = restore(backup)
        check("restore succeeds on real file db", r.status_code == 200 and r.json().get("ok"),
              "%s %s" % (r.status_code, r.text[:120]))
        items = subnets()
        check("data restored", len(items) == 1 and items[0]["name"] == "old-seg", str(items)[:120])
        grid = client.get("/api/subnets/1/grid", headers=H).json()
        cells = {c["ip"]: c for b in grid["blocks"] for c in b["cells"]}
        check("registration restored",
              (cells["192.168.50.10"]["record"] or {}).get("hostname") == "file-restore-host")
        con = sqlite3.connect(str(bkmod.DB_FILE))
        tables = {x[0] for x in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        con.close()
        check("table missing in old backup re-created", "mon_hosts" in tables)
        check("endpoint on re-created table works",
              client.get("/api/hosts", headers=H).status_code == 200)
        snaps = sorted(bkmod.BACKUP_DIR.glob("pre-restore-*.zip"))
        check("pre-restore snapshot saved", len(snaps) == 1, str([p.name for p in snaps]))
        check("no temp file left after restore",
              not (data_dir / "ipam.restore-tmp").exists())

        # —— 列表里"恢复"按钮的路径：用恢复前快照恢复，回到删除后的状态 ——
        r = restore(snaps[0].read_bytes(), snaps[0].name)
        check("restore from pre-restore snapshot",
              r.status_code == 200 and r.json().get("ok"), "%s %s" % (r.status_code, r.text[:120]))
        check("state rolled back to before restore", subnets() == [])
        check("service still healthy", client.get("/api/stats", headers=H).status_code == 200)

        # —— 数据库文件被别的连接占用：应给出明确提示并自行恢复 ——
        blocker = sqlite3.connect(str(bkmod.DB_FILE))
        blocker.execute("SELECT count(*) FROM subnets").fetchone()
        r = restore(backup)
        blocker.close()
        check("busy db file -> 409 with clear message",
              r.status_code == 409 and r.json().get("code") == "DB_FILE_BUSY",
              "%s %s" % (r.status_code, r.text[:120]))
        check("service recovers after failed restore", subnets() == [])
        check("no temp file left after failed restore",
              not (data_dir / "ipam.restore-tmp").exists())
        check("failed restore leaves no extra snapshot",
              len(list(bkmod.BACKUP_DIR.glob("pre-restore-*.zip"))) == 2)
        r = restore(backup)
        check("restore works again once file is free",
              r.status_code == 200 and r.json().get("ok"), "%s %s" % (r.status_code, r.text[:120]))
        check("data back after retry", len(subnets()) == 1)

        # —— 坏包仍然被拒绝，且不影响现有数据 ——
        r = client.post("/api/backup/restore", headers=H,
                        files={"file": ("x.zip", b"not-a-zip", "application/zip")})
        check("invalid file rejected with 400", r.status_code == 400, r.text[:80])
        check("data untouched by invalid restore", len(subnets()) == 1)


def main():
    from app import db as dbmod
    from app import backup as bkmod
    from app import settings

    tmp = Path(tempfile.mkdtemp(prefix="ipam-restore-file-"))
    saved = (dbmod.DATA_DIR, dbmod.SQLITE_FILE, bkmod.DB_FILE, bkmod.BACKUP_DIR,
             settings.CONFIG_FILE)
    try:
        (tmp / "data").mkdir()
        dbmod.DATA_DIR = tmp / "data"
        dbmod.SQLITE_FILE = dbmod.DATA_DIR / "ipam.db"
        bkmod.DB_FILE = dbmod.SQLITE_FILE
        bkmod.BACKUP_DIR = tmp / "backups"
        settings.CONFIG_FILE = tmp / "config.json"
        settings.CONFIG_FILE.write_text(
            json.dumps({"storage": {"type": "sqlite"}}), encoding="utf-8")
        run(tmp)
    finally:
        dbmod.dispose_engine()      # 连同被替换掉的旧引擎一起关
        gc.collect()                # 旧池里等回收的连接也放开,临时目录才删得掉
        dbmod._state.update(engine=None, session_factory=None, ready=False)
        (dbmod.DATA_DIR, dbmod.SQLITE_FILE, bkmod.DB_FILE, bkmod.BACKUP_DIR,
         settings.CONFIG_FILE) = saved
        shutil.rmtree(str(tmp), ignore_errors=True)

    print("\n%s：%d 项通过" % ("FILE-DB RESTORE TESTS PASSED" if not FAILS
                              else "FAILED: " + ", ".join(FAILS), len(PASSED)))
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
