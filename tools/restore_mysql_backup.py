# -*- coding: utf-8 -*-
"""从升级前 MySQL 备份恢复数据库（命令行工具，需手动确认）。

用法：
    python tools/restore_mysql_backup.py backend/backups/pre-upgrade-xxxx.zip
    python tools/restore_mysql_backup.py <备份.zip> --yes

备份包必须包含 mysql-dump.sql。导入前会尽量用 mysqldump 再留一份
pre-mysql-restore-*.sql，避免恢复操作本身没有退路。
"""
import argparse
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "backend" / "config.json"
BACKUP_DIR = ROOT / "backend" / "backups"


def storage_config() -> dict:
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        storage = cfg.get("storage") or {}
        if str(storage.get("type", "")).lower() == "mysql":
            return storage
    except Exception:
        pass
    return {}


def tool(name: str) -> str | None:
    candidates = [name]
    if name == "mysqldump":
        candidates.append("mariadb-dump")
    elif name == "mysql":
        candidates.append("mariadb")
    for candidate in candidates:
        path = shutil.which(candidate)
        if path:
            return path
    return None


def run_dump(storage: dict, out: Path) -> None:
    dump = tool("mysqldump")
    if not dump:
        raise RuntimeError("找不到 mysqldump / mariadb-dump，无法在恢复前留底")
    env = os.environ.copy()
    env["MYSQL_PWD"] = str(storage.get("password") or "")
    cmd = [
        dump,
        "--host=%s" % (storage.get("host") or "127.0.0.1"),
        "--port=%s" % (storage.get("port") or 3306),
        "--user=%s" % (storage.get("user") or "root"),
        "--single-transaction", "--quick", "--routines", "--triggers",
        "--default-character-set=utf8mb4",
        "--databases", str(storage.get("database") or "ipam"),
    ]
    with open(out, "wb") as f:
        r = subprocess.run(cmd, env=env, stdout=f, stderr=subprocess.PIPE)
    if r.returncode != 0:
        try:
            out.unlink()
        except OSError:
            pass
        raise RuntimeError("恢复前备份失败：%s" % r.stderr.decode(
            "utf-8", errors="replace")[-500:])


def main() -> int:
    ap = argparse.ArgumentParser(description="从升级前 MySQL 备份恢复数据库")
    ap.add_argument("backup", help="升级前备份 zip 文件")
    ap.add_argument("--yes", action="store_true", help="跳过交互确认")
    args = ap.parse_args()

    storage = storage_config()
    if not storage:
        print("[错误] 当前配置不是 MySQL 存储，不能用本工具恢复")
        return 2
    backup = Path(args.backup).resolve()
    if not backup.is_file():
        print("[错误] 备份文件不存在：%s" % backup)
        return 2
    try:
        zf = zipfile.ZipFile(str(backup))
    except Exception as e:
        print("[错误] 无法读取备份包：%s" % e)
        return 2
    with zf:
        if "mysql-dump.sql" not in zf.namelist():
            print("[错误] 该备份包没有 mysql-dump.sql；"
                  "请确认备份时安装了 mysqldump，或改用 JSON/数据库自身备份")
            return 2
        sql = zf.read("mysql-dump.sql")
    database = str(storage.get("database") or "ipam")
    if not args.yes:
        print("即将用 %s 覆盖 MySQL 数据库 %s。" % (backup.name, database))
        print("导入前会先尝试把当前数据库备份到 backend/backups/。")
        ans = input("确认请输入 YES：")
        if ans != "YES":
            print("已取消")
            return 1

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    pre = BACKUP_DIR / ("pre-mysql-restore-%s.sql" % stamp)
    try:
        run_dump(storage, pre)
        print("[已备份] %s" % pre)
    except Exception as e:
        print("[警告] 恢复前备份失败：%s" % e)
        if not args.yes:
            print("未继续导入。可检查 mysqldump 后重试，或用 --yes 跳过该检查。")
            return 1

    mysql = tool("mysql")
    if not mysql:
        print("[错误] 找不到 mysql / mariadb 客户端，无法导入")
        return 2

    fd, tmp_path = tempfile.mkstemp(suffix=".sql")
    os.close(fd)
    try:
        Path(tmp_path).write_bytes(sql)
        env = os.environ.copy()
        env["MYSQL_PWD"] = str(storage.get("password") or "")
        cmd = [
            mysql,
            "--host=%s" % (storage.get("host") or "127.0.0.1"),
            "--port=%s" % (storage.get("port") or 3306),
            "--user=%s" % (storage.get("user") or "root"),
            "--default-character-set=utf8mb4",
            database,
        ]
        with open(tmp_path, "rb") as f:
            r = subprocess.run(cmd, env=env, stdin=f, capture_output=True)
        if r.returncode != 0:
            print("[失败] mysql 导入返回 %s：%s" % (
                r.returncode, r.stderr.decode("utf-8", errors="replace")[-1000:]))
            print("当前数据库可能已被部分修改；恢复前备份：%s" % pre)
            return 1
        print("[完成] MySQL 数据已恢复；如需回退，可使用 %s" % pre)
        return 0
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
