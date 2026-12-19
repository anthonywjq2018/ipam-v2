# -*- coding: utf-8 -*-
"""IP 登记字段管理路由:字段的查询 / 新增 / 改名 / 启停 / 删除。

字段值保存在 ip_records.extra(JSON)中,key 为 f{id};删除字段定义
不会影响已录入的数据,只是不再展示。
"""
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from .. import audit
from ..deps import require_admin, require_db, require_user
from ..errors import ApiError
from ..models import IpField

router = APIRouter(prefix="/api/fields", tags=["fields"])


def _ser(f: IpField) -> dict:
    return {"id": f.id, "key": f.key, "label": f.label,
            "enabled": bool(f.enabled), "sort": f.sort}


def enabled_fields(db: Session):
    return (db.query(IpField).filter(IpField.enabled.is_(True))
            .order_by(IpField.sort, IpField.id).all())


@router.get("")
def list_fields(db: Session = Depends(get_db), _=Depends(require_db),
                me=Depends(require_user)):
    return {"items": [_ser(f) for f in
                      db.query(IpField).order_by(IpField.sort, IpField.id).all()]}


class FieldBody(BaseModel):
    label: str = Field(..., min_length=1, max_length=64)
    enabled: Optional[bool] = None


@router.post("")
def create_field(body: FieldBody, db: Session = Depends(get_db),
                 _=Depends(require_db), me=Depends(require_admin)):
    f = IpField(key="", label=body.label.strip(), enabled=True,
                sort=(db.query(IpField).count() or 0))
    db.add(f)
    db.flush()
    f.key = "f{}".format(f.id)  # key 依赖自增 id,插入后回填
    db.commit()
    audit.log("field.create", user=me, target=f.label)
    return {"ok": True, "id": f.id}


@router.put("/{fid}")
def update_field(fid: int, body: FieldBody, db: Session = Depends(get_db),
                 _=Depends(require_db), me=Depends(require_admin)):
    f = db.get(IpField, fid)
    if f is None:
        raise ApiError(404, "NOT_FOUND", "字段不存在")
    f.label = body.label.strip()
    if body.enabled is not None:
        f.enabled = bool(body.enabled)
    db.commit()
    audit.log("field.update", user=me, target=f.label)
    return {"ok": True}


@router.delete("/{fid}")
def delete_field(fid: int, db: Session = Depends(get_db),
                 _=Depends(require_db), me=Depends(require_admin)):
    f = db.get(IpField, fid)
    if f is None:
        raise ApiError(404, "NOT_FOUND", "字段不存在")
    db.delete(f)
    db.commit()
    audit.log("field.delete", user=me, target=f.label)
    return {"ok": True}
