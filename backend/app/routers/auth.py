# -*- coding: utf-8 -*-
"""认证路由：登录 / 当前用户 / 修改密码。"""
import time
from collections import defaultdict

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from .. import audit
from ..deps import get_current_user, require_db
from ..errors import ApiError
from ..models import User
from ..security import (check_password_strength, create_token,
                        hash_password, verify_password)
from ..settings import load_config

router = APIRouter(prefix="/api/auth", tags=["auth"])

# 登录防爆破:同用户名连续失败 5 次锁定 10 分钟(内存级,重启清零)
_LOGIN_MAX_FAILS = 5
_LOGIN_LOCK_SEC = 600
_login_fails = defaultdict(lambda: {"n": 0, "until": 0.0})


class LoginBody(BaseModel):
    username: str
    password: str


class ChangePasswordBody(BaseModel):
    old_password: str
    new_password: str


@router.post("/login")
def login(body: LoginBody, db: Session = Depends(get_db),
          _=Depends(require_db)):
    uname = body.username.strip()
    st = _login_fails[uname]
    now = time.time()
    if now < st["until"]:
        raise ApiError(423, "LOGIN_LOCKED",
                       "失败次数过多,账号已临时锁定,请 {} 分钟后再试".format(
                           max(1, round((st["until"] - now) / 60))))
    user = db.query(User).filter(User.username == uname).first()
    if user is None or not verify_password(body.password, user.password_hash):
        st["n"] += 1
        if st["n"] >= _LOGIN_MAX_FAILS:
            st["until"] = now + _LOGIN_LOCK_SEC
            st["n"] = 0
        raise ApiError(401, "BAD_CREDENTIALS", "用户名或密码错误")
    st["n"] = 0  # 登录成功清零
    audit.log("login", user=user, target=user.username)
    return {
        "token": create_token(user),
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role or "admin",
        "must_change_password": bool(user.must_change_password),
        "storage_chosen": bool(load_config().get("storage_chosen")),
    }


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role or "admin",
        "must_change_password": bool(user.must_change_password),
        "storage_chosen": bool(load_config().get("storage_chosen")),
    }


@router.post("/change-password")
def change_password(body: ChangePasswordBody,
                    user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    if not verify_password(body.old_password, user.password_hash):
        raise ApiError(400, "BAD_OLD_PASSWORD", "旧密码不正确")
    ok, msg = check_password_strength(body.new_password)
    if not ok:
        raise ApiError(400, "WEAK_PASSWORD", msg)
    if body.old_password == body.new_password:
        raise ApiError(400, "SAME_PASSWORD", "新密码不能与旧密码相同")
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    db.commit()
    return {"ok": True, "message": "密码修改成功"}


class SsoBody(BaseModel):
    ticket: str


@router.post("/sso")
def sso_login(body: SsoBody, db: Session = Depends(get_db),
              _=Depends(require_db)):
    """统一门户 SSO:验共享 sso_secret 签名的短时票据,签发本系统 token。
    用户名本地不存在时自动创建(随机密码,仅可通过 SSO 或管理员重置进入)。"""
    import secrets as _secrets

    import jwt as _jwt
    secret = load_config().get("sso_secret") or ""
    if not secret:
        raise ApiError(400, "SSO_DISABLED", "未配置统一门户登录")
    try:
        payload = _jwt.decode(body.ticket, secret, algorithms=["HS256"])
    except Exception:
        raise ApiError(401, "BAD_TICKET", "SSO 票据无效或已过期,请从门户重新进入")
    uname = str(payload.get("u") or "").strip()
    if not uname:
        raise ApiError(401, "BAD_TICKET", "SSO 票据缺少用户名")
    user = db.query(User).filter(User.username == uname).first()
    if user is None:
        user = User(username=uname,
                    password_hash=hash_password(_secrets.token_urlsafe(24)),
                    must_change_password=False, display_name=uname,
                    role="viewer")
        db.add(user)
        db.commit()
    audit.log("login.sso", user=user, target=user.username)
    return {"token": create_token(user), "username": user.username,
            "display_name": user.display_name,
            "role": user.role or "viewer",
            "must_change_password": False,
            "storage_chosen": bool(load_config().get("storage_chosen"))}
