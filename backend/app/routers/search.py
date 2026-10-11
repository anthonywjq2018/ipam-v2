# -*- coding: utf-8 -*-
"""全局搜索:IP / MAC / 登记信息(主机名、描述、扩展字段)跨子网检索。"""
import ipaddress
import json
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import require_db, require_user
from ..models import ArpEntry, IpField, IpRecord, Subnet
from ..oui import vendor_of

router = APIRouter(prefix="/api/search", tags=["search"])


def _is_ip(q: str) -> bool:
    try:
        ipaddress.IPv4Address(q)
        return True
    except ValueError:
        return False


@router.get("")
def global_search(q: str = "", limit: int = 20,
                  db: Session = Depends(get_db), _=Depends(require_db),
                  me=Depends(require_user)):
    """全局搜索:q 为 IP 前缀 / MAC / 主机名 / 描述 / 扩展字段值。
    返回带所属子网的条目,前端据此跳转网格。"""
    q = (q or "").strip()
    if len(q) < 2:
        return {"items": [], "total": 0}

    nets = []
    for sn in db.query(Subnet).order_by(Subnet.id).all():
        try:
            nets.append((sn.id, sn.name, sn.cidr, ipaddress.ip_network(sn.cidr)))
        except ValueError:
            pass

    def _subnet_of(ip_str: str) -> Optional[dict]:
        try:
            addr = ipaddress.IPv4Address(ip_str)
        except ValueError:
            return None
        for sid, name, cidr, net in nets:
            if addr in net:
                return {"id": sid, "name": name, "cidr": cidr}
        return None

    items = []
    mac_q = q.replace(":", "").replace("-", "").replace(".", "").lower()

    # 1) IP 精确/前缀匹配(ARP 与登记,登记但从未在线的地址也能搜到)
    seen = set()
    arp_rows = db.query(ArpEntry).all()
    arp_by_ip = {}
    for e in arp_rows:
        cur = arp_by_ip.get(e.ip)
        if cur is None or (e.online and not cur.online) or \
                (e.online == cur.online and (e.last_seen_at or e.collected_at) >
                 (cur.last_seen_at or cur.collected_at)):
            arp_by_ip[e.ip] = e
    if _is_ip(q) or q.replace(".", "").isdigit():
        all_ips = set(arp_by_ip) | {r.ip for r in db.query(IpRecord.ip).all()}
        for ip in sorted(all_ips):
            if ip.startswith(q):
                sn = _subnet_of(ip)
                if sn and ip not in seen:
                    seen.add(ip)
                    e = arp_by_ip.get(ip)
                    items.append({"ip": ip, "type": "ip",
                                  "mac": e.mac if e else "",
                                  "vendor": vendor_of(e.mac) if e else None,
                                  "online": bool(e.online) if e else None,
                                  "subnet": sn})
    # 2) MAC 匹配(ARP 中该 MAC 的所有 IP)
    if len(mac_q) >= 4:
        for ip, e in sorted(arp_by_ip.items()):
            if e.mac and mac_q in e.mac.lower() and ip not in seen:
                seen.add(ip)
                items.append({"ip": ip, "type": "mac", "mac": e.mac,
                              "vendor": vendor_of(e.mac),
                              "online": bool(e.online), "subnet": _subnet_of(ip)})

    # 3) 登记信息(主机名 / 描述 / 扩展字段值),文本包含
    like = "%{}%".format(q)
    fdefs = db.query(IpField).filter(IpField.enabled.is_(True)).all()
    recs = (db.query(IpRecord)
            .filter(IpRecord.hostname.like(like) | IpRecord.description.like(like)
                    | IpRecord.extra.like(like)).all())
    rec_by_ip = {r.ip: r for r in recs}
    for ip, r in sorted(rec_by_ip.items()):
        if ip in seen:
            continue
        seen.add(ip)
        matched_field = ""
        try:
            extra = json.loads(r.extra) if r.extra else {}
        except Exception:
            extra = {}
        for f in fdefs:
            v = (extra.get(f.key) or "").strip()
            if v and q.lower() in v.lower():
                matched_field = "{}:{}".format(f.label, v)
                break
        items.append({"ip": ip, "type": "record",
                      "hostname": r.hostname, "description": r.description,
                      "matched_field": matched_field, "mac": "", "vendor": None,
                      "online": None, "subnet": _subnet_of(ip)})

    items = [i for i in items if i["subnet"]]  # 不在任何子网的不跳转,不展示
    return {"total": len(items), "items": items[:max(1, min(limit, 50))]}
