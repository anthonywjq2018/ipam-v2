# -*- coding: utf-8 -*-
"""在线升级接口：上传并检查升级包 → 升级前备份 → 执行升级 → 查询结果 / 回退上一版本。

逻辑都在 app/upgrade.py；真正换文件、重启、回滚由独立进程 tools/upgrade_apply.py 完成。
"""
import os
import tempfile

from fastapi import APIRouter, Depends, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import upgrade as upgrade_mod
from ..db import get_db
from ..deps import require_user
from ..errors import ApiError
from ..models import User

router = APIRouter(prefix="/api/upgrade", tags=["upgrade"])


class UpgradeBody(BaseModel):
    id: str


@router.get("/info")
def upgrade_info(_=Depends(require_user)):
    return upgrade_mod.info()


@router.post("/inspect")
async def upgrade_inspect(file: UploadFile, _=Depends(require_user)):
    """接收升级包（边收边落盘，超过大小上限立即中止），解压并读出版本号与升级说明。"""
    ok, reason = upgrade_mod.support()
    if not ok:
        raise ApiError(400, "UPGRADE_UNSUPPORTED", reason)
    upgrade_mod.UPGRADE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="upload-", suffix=".zip",
                               dir=str(upgrade_mod.UPGRADE_DIR))
    limit_mb = upgrade_mod.MAX_ZIP // (1024 * 1024)
    size = 0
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
                out.write(chunk)
        if not size:
            raise ApiError(400, "EMPTY_FILE", "上传的文件是空的")
        rec = upgrade_mod.inspect_package(tmp)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    cur = upgrade_mod.current_version()
    here, target = upgrade_mod.parse_version(cur), upgrade_mod.parse_version(rec["version"])
    return {
        "id": rec["id"], "version": rec["version"], "built_at": rec["built_at"],
        "commit": rec["commit"], "notes": rec["notes"], "verified": rec["verified"],
        "source": rec["source"], "file_count": rec["file_count"],
        "total_size": rec["total_size"], "skipped": rec["skipped"],
        "current_version": cur, "newer": bool(target and here and target > here),
    }


@router.post("/prepare")
def upgrade_prepare(body: UpgradeBody, db: Session = Depends(get_db),
                    _=Depends(require_user)):
    """升级前备份：整库备份一份（MySQL 模式只另存配置文件）。"""
    return upgrade_mod.prepare(body.id, db)


@router.post("/apply")
async def upgrade_apply(body: UpgradeBody, me=Depends(require_user)):
    """开始升级：拉起独立执行器，随后本进程自行正常退出（响应已先返回给页面）。"""
    return upgrade_mod.apply(body.id, me.username)


@router.post("/rollback")
async def upgrade_rollback(db: Session = Depends(get_db), me=Depends(require_user)):
    """回退到上一次升级之前的版本（同样先备份、再由执行器换文件并重启）。"""
    return upgrade_mod.rollback(me.username, db)


@router.post("/cancel")
def upgrade_cancel(body: UpgradeBody, _=Depends(require_user)):
    return upgrade_mod.cancel(body.id)


@router.get("/status")
def upgrade_status(_=Depends(require_user)):
    return {"current_version": upgrade_mod.current_version(),
            "state": upgrade_mod.public_state()}
