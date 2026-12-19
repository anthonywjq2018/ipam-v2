# -*- coding: utf-8 -*-
"""Nebula IPAM · FastAPI 主入口。"""
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .db import startup_from_config
from .errors import ApiError
from . import backup as backup_mod
from .routers import auth as auth_router
from .routers import audit as audit_router
from .routers import dashboard as dashboard_router
from .routers import fields as fields_router
from .routers import governance as governance_router
from .routers import hosts as hosts_router
from .routers import reports as reports_router
from .routers import search as search_router
from .routers import setup as setup_router
from .routers import subnets as subnets_router
from .routers import switches as switches_router
from .routers import timeline as timeline_router
from .routers import topology as topology_router
from .routers import upgrade as upgrade_router
from .routers import users as users_router
from .settings import ensure_keys
from .version import APP_VERSION
from . import audit
from . import maintenance
from . import upgrade as upgrade_mod
from . import scheduler

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_keys()               # 生成 JWT / 加密密钥
    startup_from_config()       # 若已完成初始化则自动连接 MySQL
    upgrade_mod.audit_outcome()   # 上次升级/回退的结果补记进操作审计
    # 执行器要等本进程应答之后才写升级的最终结果，上面这一下往往还读不到：稍后再补记一次
    _audit_later = threading.Timer(20, upgrade_mod.audit_outcome)
    _audit_later.daemon = True    # 不拖住进程退出
    _audit_later.start()
    scheduler.start()           # 定时采集调度线程（配置停用时空转）
    scheduler.run_startup_round()  # 启动采集：立即执行一轮（collect_on_start 控制）
    backup_mod.start()          # 自动备份线程（配置停用时空转）
    reports_router.start()      # 自动巡检报告线程（配置停用时空转）
    hosts_router.start()        # 主机 tcping 定时检测线程（配置停用时空转）
    yield
    scheduler.stop()
    backup_mod.stop()
    reports_router.stop()
    hosts_router.stop()


app = FastAPI(title="Nebula IPAM", version=APP_VERSION, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def maintenance_write_guard(request: Request, call_next):
    """两件事：① 记下这一请求的来源地址，操作审计写日志时取用；② 升级期间冻结写接口
    （登录和只读查询保留）。"""
    audit.set_request_ip(request.client.host if request.client else "")
    if (maintenance.is_active() and
            request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}):
        path = request.url.path.rstrip("/") or "/"
        # 登录本身只读，允许用户在维护期间继续查看状态；升级申请请求已经
        # 在 begin() 之前进入，不会被这里拦住。
        if path not in {"/api/auth/login", "/api/auth/sso"}:
            return JSONResponse(
                status_code=409,
                content={
                    "code": "MAINTENANCE",
                    "detail": "系统正在升级/维护，暂时禁止写入，请稍后刷新重试",
                },
                headers={"Retry-After": "5"},
            )
    return await call_next(request)


@app.exception_handler(ApiError)
async def api_error_handler(_req: Request, exc: ApiError):
    return JSONResponse(status_code=exc.status_code,
                        content={"code": exc.code, "detail": exc.message})


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_req: Request, exc: StarletteHTTPException):
    detail = exc.detail if isinstance(exc.detail, str) else "请求错误"
    code = "UNAUTHORIZED" if exc.status_code == 401 else "HTTP_ERROR"
    return JSONResponse(status_code=exc.status_code,
                        content={"code": code, "detail": detail})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_req: Request, exc: RequestValidationError):
    try:
        msg = list(exc.errors())[0].get("msg", "参数错误")
    except Exception:
        msg = "参数错误"
    return JSONResponse(status_code=422,
                        content={"code": "BAD_REQUEST", "detail": msg})


log = logging.getLogger("ipam")


@app.exception_handler(Exception)
async def fallback_error_handler(_req: Request, exc: Exception):
    # 内部错误详情(可能含 SQL/路径)不回传客户端,连同堆栈记入服务端日志
    # (backend/logs/ipam.log,由 run.py 的日志配置落盘)
    log.error("未处理异常 %s %s", _req.method, _req.url.path,
              exc_info=(type(exc), exc, exc.__traceback__))
    return JSONResponse(status_code=500,
                        content={"code": "SERVER_ERROR",
                                 "detail": "服务器内部错误，详情见服务端日志 backend/logs/ipam.log"})


app.include_router(setup_router.router)
app.include_router(upgrade_router.router)
app.include_router(backup_mod.router)
app.include_router(auth_router.router)
app.include_router(audit_router.router)
app.include_router(users_router.router)
app.include_router(switches_router.router)
app.include_router(subnets_router.router)
app.include_router(dashboard_router.router)
app.include_router(fields_router.router)
app.include_router(governance_router.router)
app.include_router(hosts_router.router)
app.include_router(reports_router.router)
app.include_router(timeline_router.router)
app.include_router(topology_router.router)
app.include_router(search_router.router)
app.include_router(upgrade_router.router)

app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True),
          name="frontend")
