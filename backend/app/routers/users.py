# -*- coding: utf-8 -*-
"""管理员维护用户角色。"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..deps import require_admin, require_db
from ..errors import ApiError
from ..models import User

router = APIRouter(prefix="/api/users", tags=["users"])
ROLES = {"admin", "operator", "viewer"}


def _ser(u: User) -> dict:
    return {
        "id": u.id, "username": u.username,
        "display_name": u.display_name or "",
        "role": u.role or "admin",
        "created_at": u.created_at.strftime("%Y-%m-%d %H:%M:%S")
        if u.created_at else None,
    }


@router.get("")
def list_users(db: Session = Depends(get_db), _=Depends(require_db),
               me=Depends(require_admin)):
    rows = db.query(User).order_by(User.id).all()
    return {"items": [_ser(u) for u in rows]}


class RoleBody(BaseModel):
    role: str


@router.put("/{uid}/role")
def set_role(uid: int, body: RoleBody, db: Session = Depends(get_db),
             _=Depends(require_db), me=Depends(require_admin)):
    role = body.role.strip().lower()
    if role not in ROLES:
        raise ApiError(400, "BAD_ROLE", "角色仅支持 admin / operator / viewer")
    user = db.get(User, uid)
    if user is None:
        raise ApiError(404, "NOT_FOUND", "用户不存在")
    if (user.role or "admin") == "admin" and role != "admin":
        admins = db.query(User).filter(User.role == "admin").count()
        if admins <= 1:
            raise ApiError(409, "LAST_ADMIN", "不能降级最后一个管理员")
    old = user.role or "admin"
    user.role = role
    db.commit()
    audit.log("user.role", user=me, target=user.username,
              detail={"from": old, "to": role})
    return {"ok": True, "user": _ser(user)}

