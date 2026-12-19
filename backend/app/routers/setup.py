# -*- coding: utf-8 -*-
"""存储方案路由：状态查询、MySQL 连接测试、SQLite/MySQL 方案选择与切换。"""
from typing import Optional

from pydantic import BaseModel, Field
from sqlalchemy import create_engine, text
from fastapi import APIRouter, Depends

from ..db import get_session_factory, schema_status
from .. import audit
from ..deps import require_admin, require_admin_loose
from ..errors import ApiError
from ..models import User
from ..settings import load_config, save_config
from ..version import APP_STARTED_AT, APP_VERSION

router = APIRouter(prefix="/api/setup", tags=["setup"])

VENDORS = [
    {"value": "huawei", "label": "华为"},
    {"value": "h3c", "label": "新华三 / H3C"},
    {"value": "cisco", "label": "思科"},
]


@router.get("/status")
def setup_status():
    cfg = load_config()
    storage = cfg.get("storage") or {"type": "sqlite"}
    public = {"type": storage.get("type", "sqlite")}
    if storage.get("type") == "mysql":
        public.update({
            "host": storage.get("host"),
            "port": storage.get("port"),
            "database": storage.get("database"),
        })
    admin_exists = False
    from ..db import is_ready
    if is_ready():
        try:
            Session = get_session_factory()
            if Session is not None:
                with Session() as db:
                    admin_exists = db.query(User).count() > 0
        except Exception:
            admin_exists = False
    from ..db import current_storage, is_fallback, last_error
    sched = cfg.get("scheduler") or {}
    # version 给在线升级的执行器核对「新版本是否真的起来了」，页面上的版本号也取自这里；
    # started_at 用来区分「重启过的新进程」和还没退出的旧进程
    return {
        "version": APP_VERSION,
        "started_at": APP_STARTED_AT,
        "storage": public,
        "storage_chosen": bool(cfg.get("storage_chosen")),
        "running_storage": current_storage(),
        "database_ready": is_ready(),
        "database_error": last_error(),
        "schema": schema_status(),
        "fallback": is_fallback(),
        "admin_exists": admin_exists,
        "vendors": VENDORS,
        "scheduler": {"enabled": bool(sched.get("enabled")),
                      "interval_min": int(sched.get("interval_min") or 30),
                      "collect_on_start": bool(sched.get("collect_on_start", True))},
    }


class MysqlForm(BaseModel):
    host: str = Field("127.0.0.1", description="MySQL 主机")
    port: int = Field(3306, ge=1, le=65535)
    user: str = Field("root", description="数据库用户名")
    password: str = Field("", description="数据库密码")
    database: str = Field("ipam", description="库名")


def _server_engine(form: MysqlForm):
    from ..db import build_url

    return create_engine(
        build_url(form.model_dump(), with_database=False),
        pool_pre_ping=True, future=True,
        connect_args={"connect_timeout": 6},
    )


@router.post("/test")
def test_connection(form: MysqlForm, _=Depends(require_admin_loose)):
    """测试 MySQL 连接（不落盘、不切换）。"""
    try:
        eng = _server_engine(form)
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
            row = conn.execute(text(
                "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA "
                "WHERE SCHEMA_NAME=:n"), {"n": form.database}).fetchone()
        eng.dispose()
        audit.log("setup.test_db", target=form.host,
                  detail={"database": form.database})
        return {"ok": True, "database_exists": bool(row)}
    except Exception as e:
        raise ApiError(400, "DB_CONNECT_FAILED", "连接失败：{}".format(e))


class SchedulerBody(BaseModel):
    enabled: bool
    interval_min: int = Field(30, ge=1, le=24 * 60)
    collect_on_start: bool = True


@router.post("/scheduler")
def save_scheduler(body: SchedulerBody, user=Depends(require_admin)):
    """保存定时采集配置;保存后调度器立即按新配置生效(启用时先执行一轮)。"""
    from .. import scheduler as sched

    cfg = load_config()
    cfg["scheduler"] = {"enabled": body.enabled,
                        "interval_min": body.interval_min,
                        "collect_on_start": body.collect_on_start}
    save_config(cfg)
    sched.on_config_changed()
    audit.log("setup.scheduler", user=user,
              detail={"enabled": body.enabled, "interval_min": body.interval_min,
                      "collect_on_start": body.collect_on_start})
    msg = ("定时采集已启用，每 {} 分钟一轮（启用后立即执行一次）".format(
        body.interval_min) if body.enabled else "定时采集已停用")
    msg += "；服务启动时{}立即采集一轮".format(
        "会" if body.collect_on_start else "不会")
    return {"ok": True, "scheduler": cfg["scheduler"], "message": msg}


class StorageChoice(BaseModel):
    type: str  # "sqlite" | "mysql"
    host: Optional[str] = None
    port: int = 3306
    user: Optional[str] = None
    password: Optional[str] = None
    database: str = "ipam"
    migrate_data: bool = True  # 切 MySQL 时同时迁移全部业务数据


@router.post("/storage")
def choose_storage(body: StorageChoice,
                   user=Depends(require_admin_loose)):
    """选择/切换存储方案。要求已登录且已完成改密。

    切 MySQL 且 migrate_data=true 时,把当前 SQLite 库的全部数据
    (账号/交换机/子网/ARP/登记/备注/报告)按依赖序复制过去并逐表校验,
    任一步失败自动回退 SQLite,原库不受影响。
    """
    from sqlalchemy import create_engine as _ce

    from ..db import (SQLITE_FILE, copy_all_data, create_tables,
                      current_storage, get_engine, init_mysql_engine,
                      init_sqlite_engine, migrate_user, post_create,
                      seed_admin)

    if user.must_change_password:
        raise ApiError(403, "PWD_CHANGE_REQUIRED", "请先修改初始密码")

    if body.type == "sqlite":
        try:
            init_sqlite_engine()
            create_tables()
            post_create()
            seed_admin()
            migrate_user(user)
        except Exception as e:
            raise ApiError(500, "STORAGE_SWITCH_FAILED",
                           "切换本地存储失败：{}".format(e))
        storage = {"type": "sqlite"}
    elif body.type == "mysql":
        form = MysqlForm(host=body.host or "127.0.0.1", port=body.port,
                         user=body.user or "root",
                         password=body.password or "",
                         database=body.database or "ipam")
        migrate = body.migrate_data
        if migrate and current_storage() != "sqlite":
            raise ApiError(400, "MIGRATE_SRC_NOT_SQLITE",
                           "数据迁移仅支持从当前 SQLite 库迁出;请先切回 SQLite 再操作")
        try:
            eng = _server_engine(form)
            with eng.connect() as conn:
                conn.execution_options(
                    isolation_level="AUTOCOMMIT").execute(text(
                    "CREATE DATABASE IF NOT EXISTS `{}` "
                    "DEFAULT CHARACTER SET utf8mb4 "
                    "COLLATE utf8mb4_general_ci".format(form.database)))
            eng.dispose()

            copied = None
            src_engine = None
            if migrate:
                # 独立只读引擎读当前 SQLite 文件(引擎随后会被替换)
                src_engine = _ce(
                    "sqlite:///{}".format(SQLITE_FILE),
                    connect_args={"check_same_thread": False, "timeout": 30},
                    future=True)
            init_mysql_engine(form.model_dump(), test=True)
            create_tables()
            if migrate:
                # 持采集锁复制,阻止定时/手动采集并发写造成两边不一致
                from .switches import _collect_lock
                with _collect_lock:
                    copied = copy_all_data(src_engine, get_engine())
                src_engine.dispose()
                if copied and copied.get("users", 0) == 0:
                    raise RuntimeError("迁移校验失败：账号表为空")
            else:
                post_create()
                seed_admin()
                migrate_user(user)
        except ApiError:
            raise
        except Exception as e:
            # 迁移/建库失败 → 回退 SQLite,原数据不受影响
            try:
                init_sqlite_engine()
                create_tables()
            except Exception:
                pass
            raise ApiError(400, "STORAGE_SWITCH_FAILED",
                           "切换 MySQL 失败（已回退本地 SQLite）：{}".format(e))
        storage = {"type": "mysql", **form.model_dump()}
    else:
        raise ApiError(400, "BAD_STORAGE_TYPE", "不支持的存储类型")

    cfg = load_config()
    cfg["storage"] = storage
    cfg["storage_chosen"] = True
    save_config(cfg)
    audit.log("setup.storage", user=user, target=storage.get("type", ""),
              detail={"migrate": body.migrate_data})
    return {"ok": True, "storage": storage,
            "message": "存储方案已保存"}
