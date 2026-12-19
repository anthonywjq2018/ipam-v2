# -*- coding: utf-8 -*-
"""FastAPI 依赖：数据库就绪检查、JWT 认证、首次登录强制改密守卫。"""
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .db import get_db, is_ready, last_error
from .errors import ApiError
from .models import User
from .security import decode_token
from .settings import load_config

_bearer = HTTPBearer(auto_error=False)


def require_db():
    """业务接口前置检查：数据库必须已连接（默认 SQLite 始终可用）。"""
    if not is_ready():
        raise ApiError(503, "DB_NOT_READY",
                       "数据库未连接：{}".format(last_error() or "请重启服务或检查存储配置"))


def _authenticate(
    creds: HTTPAuthorizationCredentials = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    if creds is None:
        raise ApiError(401, "UNAUTHORIZED", "未登录或令牌缺失")
    try:
        payload = decode_token(creds.credentials)
    except Exception:
        raise ApiError(401, "TOKEN_INVALID", "登录已过期，请重新登录")
    user = db.query(User).filter(User.id == payload.get("uid")).first()
    if user is None:
        raise ApiError(401, "USER_GONE", "用户不存在")
    return user


def get_current_user(user: User = Depends(_authenticate)) -> User:
    """宽松认证：允许 must_change_password 状态（login/me/change-password 使用）。"""
    return user


def require_user(user: User = Depends(_authenticate)) -> User:
    """严格认证：完成「改密 + 存储方案选择」引导前禁止访问业务接口。"""
    if user.must_change_password:
        raise ApiError(403, "PWD_CHANGE_REQUIRED", "首次登录请先修改初始密码")
    if not load_config().get("storage_chosen"):
        raise ApiError(403, "STORAGE_SETUP_REQUIRED", "请先选择数据存储方案")
    return user


def _role(user: User) -> str:
    return str(getattr(user, "role", "") or "admin").lower()


def require_operator(user: User = Depends(require_user)) -> User:
    """管理员或操作员：允许业务写操作，不允许系统级危险操作。"""
    if _role(user) not in ("admin", "operator"):
        raise ApiError(403, "FORBIDDEN", "当前账号没有操作权限")
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    """系统设置、升级、备份恢复、存储切换等仅管理员可执行。"""
    if _role(user) != "admin":
        raise ApiError(403, "FORBIDDEN", "该操作仅管理员可执行")
    return user


def require_admin_loose(user: User = Depends(get_current_user)) -> User:
    """首次存储选择等初始化接口使用：要求管理员，但允许尚未选择存储方案。"""
    if _role(user) != "admin":
        raise ApiError(403, "FORBIDDEN", "该操作仅管理员可执行")
    return user
