# -*- coding: utf-8 -*-
"""管理员操作审计查询接口。"""
from fastapi import APIRouter, Depends
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import require_admin, require_db
from ..models import AuditLog

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_audit(page: int = 1, size: int = 50, action: str = "",
               q: str = "", db: Session = Depends(get_db),
               _=Depends(require_db), me=Depends(require_admin)):
    page = max(1, page)
    size = max(1, min(size, 200))
    query = db.query(AuditLog)
    if action.strip():
        query = query.filter(AuditLog.action == action.strip())
    if q.strip():
        kw = "%" + q.strip() + "%"
        query = query.filter(or_(AuditLog.username.like(kw),
                                 AuditLog.target.like(kw),
                                 AuditLog.detail.like(kw)))
    total = query.count()
    rows = (query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .offset((page - 1) * size).limit(size).all())
    return {
        "total": total, "page": page, "size": size,
        "items": [{
            "id": r.id, "username": r.username, "role": r.role,
            "action": r.action, "target": r.target, "detail": r.detail,
            "ip": r.ip,
            "created_at": r.created_at.strftime("%Y-%m-%d %H:%M:%S")
            if r.created_at else None,
        } for r in rows],
    }

