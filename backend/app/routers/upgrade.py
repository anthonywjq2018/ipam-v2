# -*- coding: utf-8 -*-
"""在线升级接口（仅管理员）：上传并检查升级包 → 升级前备份 → 执行升级 → 查询结果、
回退上一版本、升级记录、升级包签名设置。

逻辑都在 app/upgrade.py；真正换文件、重启、回滚由独立进程 tools/upgrade_apply.py 完成。
"""
import hashlib
import os
import tempfile

from fastapi import APIRouter, Depends, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .. import upgrade as upgrade_mod
from ..db import get_db
from ..deps import require_admin
from ..errors import ApiError

router = APIRouter(prefix="/api/upgrade", tags=["upgrade"],
                   dependencies=[Depends(require_admin)])


class UpgradeBody(BaseModel):
    id: str


class SecurityBody(BaseModel):
    public_key: str = ""
    require_signature: bool = False


@router.get("/info")
def upgrade_info():
    return upgrade_mod.info()


@router.post("/inspect")
async def upgrade_inspect(file: UploadFile):
    """接收升级包（边收边落盘并算 SHA-256，超过大小上限立即中止），解压并读出版本号、
    升级说明、签名状态，再做一次数据库预检。"""
    ok, reason = upgrade_mod.support()
    if not ok:
        raise ApiError(400, "UPGRADE_UNSUPPORTED", reason)
    upgrade_mod.UPGRADE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="upload-", suffix=".zip",
                               dir=str(upgrade_mod.UPGRADE_DIR))
    limit_mb = upgrade_mod.MAX_ZIP // (1024 * 1024)
    size, digest = 0, hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > upgrade_mod.MAX_ZIP:
                    raise ApiError(413, "TOO_LARGE",
                                   "升级包超过 %dMB 上限" % limit_mb)
                digest.update(chunk)
                out.write(chunk)
        if not size:
            raise ApiError(400, "EMPTY_FILE", "上传的文件是空的")
        # 解压、语法预检、逐文件校验是好几秒的同步计算（装有杀毒软件的机器上更久），
        # 放到线程里做；这个路由是 async 的，直接调用会把整个服务卡到检查结束
        rec = await run_in_threadpool(upgrade_mod.inspect_package, tmp, digest.hexdigest(),
                                      (file.filename or "")[:120])
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    cur = upgrade_mod.current_version()
    here = upgrade_mod.parse_version(cur)
    target = upgrade_mod.parse_version(rec["version"])
    db = await run_in_threadpool(upgrade_mod.database_check)
    warnings = list(rec["warnings"])
    if db.get("warning"):
        warnings.append(db["warning"])
    return {
        "id": rec["id"], "version": rec["version"], "built_at": rec["built_at"],
        "commit": rec["commit"], "summary": rec["summary"], "notes": rec["notes"],
        "verified": rec["verified"], "source": rec["source"],
        "requires_restart": rec["requires_restart"],
        "file_count": rec["file_count"], "total_size": rec["total_size"],
        "skipped": rec["skipped"], "sha256": rec["sha256"], "name": rec["name"],
        "current_version": cur,
        "newer": bool(target and here and target > here),
        "same": bool(target and here and target == here),
        "lower": rec["lower"],
        "signature": rec["signature"], "warnings": warnings, "db": db,
    }


@router.post("/prepare")
def upgrade_prepare(body: UpgradeBody, db: Session = Depends(get_db)):
    """升级前备份：整库备份一份（MySQL 模式导出 JSON，本机有 mysqldump 时附 SQL）。"""
    return upgrade_mod.prepare(body.id, db)


@router.post("/apply")
async def upgrade_apply(body: UpgradeBody, me=Depends(require_admin)):
    """开始升级：拉起独立执行器，随后本进程自行正常退出（响应已先返回给页面）。"""
    return upgrade_mod.apply(body.id, me.username)


@router.post("/rollback")
async def upgrade_rollback(db: Session = Depends(get_db), me=Depends(require_admin)):
    """回退到上一次升级之前的版本（同样先备份、再由执行器换文件并重启）。"""
    return upgrade_mod.rollback(me.username, db)


@router.post("/cancel")
def upgrade_cancel(body: UpgradeBody):
    return upgrade_mod.cancel(body.id)


@router.get("/status")
def upgrade_status():
    return {"current_version": upgrade_mod.current_version(),
            "state": upgrade_mod.public_state(),
            "maintenance": upgrade_mod.maintenance.snapshot()}


@router.get("/history")
def upgrade_history():
    """最近 50 次升级 / 回退（时间、操作人、版本、升级包校验值、备份、结果）。"""
    return {"items": upgrade_mod.history()}


@router.get("/security")
def get_security():
    return upgrade_mod.security_info()


@router.post("/security")
def set_security(body: SecurityBody, me=Depends(require_admin)):
    return upgrade_mod.set_security(body.public_key, body.require_signature, me.username)
