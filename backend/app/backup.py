# -*- coding: utf-8 -*-
"""系统备份与恢复。

备份包为 zip,内容白名单:
    ipam.db        SQLite 数据库快照(sqlite backup API 一致性复制)
    secret_key.txt JWT 签名密钥
    fernet_key.txt 交换机口令加密密钥
    manifest.json  应用标识 / 版本 / 时间 / 数据量

恢复前严格校验(SQLite 魔数 + integrity_check + 必需表 + 密钥长度 +
manifest 应用标识),并自动保存 pre-restore 快照。自动备份由独立线程
按配置(config.json backup 节)执行,保留最近 N 份。

注:整库备份/恢复面向默认 SQLite 存储;MySQL 模式暂不支持。
"""
import io
import json
import re
import sqlite3
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import db as dbmod
from .db import get_db
from .deps import require_db, require_user
from .errors import ApiError
from .settings import load_config, save_config
from .models import ArpEntry, Subnet, Switch

router = APIRouter(prefix="/api/backup", tags=["backup"])

APP_DIR = Path(__file__).resolve().parent.parent  # backend/
BACKUP_DIR = APP_DIR / "backups"
DB_FILE = dbmod.DATA_DIR / "ipam.db"
BACKUP_KEEP_MAX = 30
_ZIP_ENTRIES = {"ipam.db", "secret_key.txt", "fernet_key.txt", "manifest.json"}
_SAFE_NAME = re.compile(r"^[\w.\-]+\.zip$")


# ---------------------------------------------------------------- 生成
def _dump_sqlite_bytes() -> bytes:
    """从当前引擎做一致性快照(sqlite backup API,兼容文件库与内存库)。"""
    import os
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".ipam-bak")
    os.close(fd)
    try:
        engine = dbmod.get_engine()
        with engine.connect() as conn:
            src = conn.connection          # SQLAlchemy 2.0: DBAPI 连接
            dst = sqlite3.connect(path)
            try:
                src.backup(dst)
            finally:
                dst.close()
        return Path(path).read_bytes()
    finally:
        try:
            os.unlink(path)
        except Exception:
            pass


def _counts(db: Session) -> dict:
    return {"switches": db.query(Switch).count(),
            "subnets": db.query(Subnet).count(),
            "arp_entries": db.query(ArpEntry).count()}


def build_backup_zip(db: Session) -> bytes:
    cfg = load_config()
    manifest = {
        "app": "nebula-ipam", "format": 1,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "storage": "sqlite",
        "counts": _counts(db),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("ipam.db", _dump_sqlite_bytes())
        z.writestr("secret_key.txt", cfg.get("secret_key") or "")
        z.writestr("fernet_key.txt", cfg.get("fernet_key") or "")
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
    return buf.getvalue()


# ---------------------------------------------------------------- 校验与恢复
def _validate_backup(zf: zipfile.ZipFile) -> None:
    import os
    import tempfile
    names = set(zf.namelist())
    if names != _ZIP_ENTRIES:
        raise ApiError(400, "BAD_ZIP",
                       "备份包结构不正确(应为系统导出的 zip,含 {})"
                       .format(", ".join(sorted(_ZIP_ENTRIES))))
    db_bytes = zf.read("ipam.db")
    if not db_bytes.startswith(b"SQLite format 3\x00"):
        raise ApiError(400, "BAD_DB", "备份包中的数据库文件损坏(非 SQLite 格式)")
    fd, path = tempfile.mkstemp(suffix=".ipam-chk")
    os.close(fd)
    try:
        Path(path).write_bytes(db_bytes)
        conn = sqlite3.connect(path)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            if not row or row[0] != "ok":
                raise ApiError(400, "BAD_DB", "备份数据库完整性校验未通过")
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            for need in ("users", "switches", "subnets", "arp_entries"):
                if need not in tables:
                    raise ApiError(400, "BAD_DB",
                                   "备份数据库缺少必需表 {}".format(need))
        finally:
            conn.close()
    finally:
        try:
            os.unlink(path)
        except Exception:
            pass
    if len(zf.read("fernet_key.txt").strip()) != 44:
        raise ApiError(400, "BAD_KEY", "备份包加密密钥无效(交换机口令将无法解密)")
    if len(zf.read("secret_key.txt").strip()) < 32:
        raise ApiError(400, "BAD_KEY", "备份包 JWT 密钥无效")
    try:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    except Exception:
        raise ApiError(400, "BAD_MANIFEST", "备份包 manifest 无效")
    if manifest.get("app") != "nebula-ipam":
        raise ApiError(400, "BAD_MANIFEST", "该备份包不属于 Nebula IPAM")


def _write_snapshot(prefix: str, data: bytes) -> str:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    name = "{}-{}.zip".format(prefix, datetime.now().strftime("%Y%m%d-%H%M%S"))
    (BACKUP_DIR / name).write_bytes(data)
    return name


def restore_backup_bytes(data: bytes) -> dict:
    """校验 → pre-restore 快照 → 覆盖 db 与密钥 → 重建引擎。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        raise ApiError(400, "BAD_ZIP", "无法解析备份包(不是有效的 zip 文件)")
    with zf:
        _validate_backup(zf)
        db_bytes = zf.read("ipam.db")
        secret = zf.read("secret_key.txt").decode("utf-8").strip()
        fernet = zf.read("fernet_key.txt").decode("utf-8").strip()
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except Exception:
            manifest = {}

    # 覆盖前先给当前状态留快照
    pre = None
    if DB_FILE.exists():
        try:
            from .db import get_session_factory
            with get_session_factory()() as s:
                pre = _write_snapshot("pre-restore", build_backup_zip(s))
        except Exception:
            pre = None

    dbmod.DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DB_FILE.with_suffix(".restore-tmp")
    tmp.write_bytes(db_bytes)
    dbmod.reinit_sqlite_engine()          # 释放旧连接
    tmp.replace(DB_FILE)                  # 原子替换
    dbmod.reinit_sqlite_engine()          # 用新文件重建引擎(建表幂等补齐)

    cfg = load_config()
    cfg["secret_key"] = secret
    cfg["fernet_key"] = fernet
    save_config(cfg)
    return {"ok": True, "pre_restore": pre, "manifest": manifest}


# ---------------------------------------------------------------- 自动备份线程
_stop = threading.Event()
_thread = None


def start() -> None:
    global _thread
    stop()
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="ipam-backup")
    _thread.start()


def stop() -> None:
    _stop.set()


def _loop() -> None:
    while not _stop.wait(60):
        try:
            cfg = (load_config().get("backup") or {})
            if not cfg.get("enabled"):
                continue
            interval = max(1, int(cfg.get("interval_hours") or 24)) * 3600
            last = float(cfg.get("last_run") or 0)
            now = time.time()
            if last and now - last < interval:
                continue
            _run_auto_backup()
        except Exception:
            pass  # 下一轮再试


def _run_auto_backup() -> None:
    from .db import get_session_factory
    with get_session_factory()() as s:
        data = build_backup_zip(s)
    name = _write_snapshot("auto", data)
    _prune_autos(int((load_config().get("backup") or {}).get("keep") or 7))
    cfg = load_config()
    cfg.setdefault("backup", {})
    cfg["backup"]["last_run"] = time.time()
    save_config(cfg)
    return name


def _prune_autos(keep: int) -> None:
    keep = max(1, min(keep, BACKUP_KEEP_MAX))
    autos = sorted([p for p in BACKUP_DIR.glob("auto-*.zip")],
                   key=lambda p: p.name, reverse=True)
    for p in autos[keep:]:
        try:
            p.unlink()
        except Exception:
            pass


# ---------------------------------------------------------------- 接口
@router.get("/list")
def list_backups(_=Depends(require_db), me=Depends(require_user)):
    items = []
    if BACKUP_DIR.exists():
        for p in sorted(BACKUP_DIR.glob("*.zip"), key=lambda x: x.name, reverse=True):
            st = p.stat()
            kind = ("pre-restore" if p.name.startswith("pre-restore-")
                    else "auto" if p.name.startswith("auto-") else "manual")
            items.append({"name": p.name, "kind": kind,
                          "size": st.st_size,
                          "created_at": datetime.fromtimestamp(st.st_mtime)
                          .strftime("%Y-%m-%d %H:%M:%S")})
    return {"items": items, "dir": str(BACKUP_DIR)}


@router.get("/export")
def export_backup(db: Session = Depends(get_db), _=Depends(require_db),
                  me=Depends(require_user)):
    if dbmod.current_storage() != "sqlite":
        raise ApiError(400, "NOT_SQLITE", "整库备份仅支持 SQLite 存储模式")
    data = build_backup_zip(db)
    fname = "ipam-backup-{}.zip".format(datetime.now().strftime("%Y%m%d-%H%M%S"))
    from urllib.parse import quote
    from fastapi.responses import Response
    return Response(content=data, media_type="application/zip", headers={
        "Content-Disposition":
            "attachment; filename*=UTF-8''{}".format(quote(fname))})


@router.post("/restore")
async def restore_backup(file: UploadFile, _=Depends(require_db),
                         me=Depends(require_user)):
    if dbmod.current_storage() != "sqlite":
        raise ApiError(400, "NOT_SQLITE", "整库恢复仅支持 SQLite 存储模式")
    data = await file.read()
    if not data:
        raise ApiError(400, "EMPTY_FILE", "备份文件为空")
    if len(data) > 200 * 1024 * 1024:
        raise ApiError(400, "TOO_LARGE", "备份文件超过 200MB 上限")
    result = restore_backup_bytes(data)
    msg = "恢复完成"
    if result.get("pre_restore"):
        msg += "(原状态已保存为 {})".format(result["pre_restore"])
    return {"ok": True, "message": msg, "manifest": result.get("manifest")}


class BackupConfigBody(BaseModel):
    enabled: bool = False
    interval_hours: int = Field(default=24, ge=1, le=168)
    keep: int = Field(default=7, ge=1, le=30)


@router.get("/config")
def get_backup_config(_=Depends(require_db), me=Depends(require_user)):
    cfg = load_config().get("backup") or {}
    last = cfg.get("last_run")
    return {"enabled": bool(cfg.get("enabled")),
            "interval_hours": cfg.get("interval_hours") or 24,
            "keep": cfg.get("keep") or 7,
            "last_run": (datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M:%S")
                         if last else None)}


@router.post("/config")
def set_backup_config(body: BackupConfigBody, _=Depends(require_db),
                      me=Depends(require_user)):
    cfg = load_config()
    cfg["backup"] = {**(cfg.get("backup") or {}),
                     "enabled": body.enabled,
                     "interval_hours": body.interval_hours,
                     "keep": body.keep}
    if not body.enabled:
        cfg["backup"]["last_run"] = 0
    save_config(cfg)
    return {"ok": True, "backup": cfg["backup"],
            "message": "自动备份已{}".format("启用" if body.enabled else "停用")}


@router.get("/download/{name}")
def download_backup(name: str, _=Depends(require_db), me=Depends(require_user)):
    if not _SAFE_NAME.match(name):
        raise ApiError(400, "BAD_NAME", "文件名不合法")
    p = BACKUP_DIR / name
    if not p.exists():
        raise ApiError(404, "NOT_FOUND", "备份文件不存在")
    return FileResponse(str(p), media_type="application/zip", filename=name)


@router.delete("/{name}")
def delete_backup(name: str, _=Depends(require_db), me=Depends(require_user)):
    if not _SAFE_NAME.match(name):
        raise ApiError(400, "BAD_NAME", "文件名不合法")
    p = BACKUP_DIR / name
    if not p.exists():
        raise ApiError(404, "NOT_FOUND", "备份文件不存在")
    p.unlink()
    return {"ok": True}
