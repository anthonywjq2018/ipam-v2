# -*- coding: utf-8 -*-
"""设备时间线：IP 的上线 / 掉线 / MAC 变更历史事件查询。"""
import ipaddress

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import require_db, require_user
from ..errors import ApiError
from ..models import ArpEvent
from ..oui import vendor_of

router = APIRouter(prefix="/api/timeline", tags=["timeline"])

EVENT_CN = {"online": "上线", "offline": "离线", "mac_change": "MAC 变更"}


@router.get("")
def ip_timeline(ip: str, limit: int = 50,
                db: Session = Depends(get_db), _=Depends(require_db),
                me=Depends(require_user)):
    """按 IP 查询设备时间线（新事件在前）。事件由采集 upsert 自动记录。"""
    try:
        ip_str = str(ipaddress.IPv4Address(ip.strip()))
    except ValueError:
        raise ApiError(400, "BAD_IP", "IP 地址格式不正确")
    limit = max(1, min(limit, 200))
    q = db.query(ArpEvent).filter(ArpEvent.ip == ip_str)
    total = q.count()
    items = (q.order_by(ArpEvent.occurred_at.desc(), ArpEvent.id.desc())
             .limit(limit).all())
    return {"ip": ip_str, "total": total, "items": [{
        "event": e.event, "event_cn": EVENT_CN.get(e.event, e.event),
        "mac": e.mac, "vendor": vendor_of(e.mac),
        "old_mac": e.old_mac, "old_vendor": vendor_of(e.old_mac),
        "switch_name": e.switch_name,
        "occurred_at": (e.occurred_at.strftime("%Y-%m-%d %H:%M:%S")
                        if e.occurred_at else None),
    } for e in items]}
