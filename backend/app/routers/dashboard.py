# -*- coding: utf-8 -*-
"""仪表盘统计路由。"""
import ipaddress
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import require_db, require_operator, require_user
from ..errors import ApiError
from ..models import (ArpEntry, ArpEvent, CollectLog, IpRecord, MacIpChange,
                      PortEvent, PortNote, Subnet, Switch)
from ..oui import vendor_of

router = APIRouter(prefix="/api/stats", tags=["dashboard"])


def _fmt(t):
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else None


@router.get("")
def stats(db: Session = Depends(get_db), _=Depends(require_db),
          me=Depends(require_user)):
    subnets = db.query(Subnet).order_by(Subnet.id).all()
    switches = db.query(Switch).order_by(Switch.id).all()
    arp_count = db.query(ArpEntry).count()
    record_count = db.query(IpRecord).count()

    arp_online, arp_offline = set(), set()
    for ip, online in db.query(ArpEntry.ip, ArpEntry.online).all():
        try:
            i = int(ipaddress.IPv4Address(ip))
        except ValueError:
            continue
        (arp_online if online else arp_offline).add(i)
    rec_ints = {}
    for r in db.query(IpRecord).filter(IpRecord.status != "free").all():
        try:
            rec_ints.setdefault(r.subnet_id, set()).add(
                int(ipaddress.IPv4Address(r.ip)))
        except ValueError:
            pass

    usable_total, used_total = 0, 0
    subnet_stats = []
    for sn in subnets:
        net = ipaddress.ip_network(sn.cidr)
        usable = (2 ** (24 - net.prefixlen)) * 254
        lo, hi = int(net.network_address), int(net.broadcast_address)
        in_arp = {i for i in arp_online if lo <= i <= hi}
        in_off = {i for i in arp_offline if lo <= i <= hi} - in_arp
        reg = {i for i in (rec_ints.get(sn.id, set()) - in_arp - in_off)
               if lo <= i <= hi}
        used = len(in_arp | in_off | reg)
        usable_total += usable
        used_total += used
        subnet_stats.append({
            "id": sn.id, "name": sn.name, "cidr": sn.cidr,
            "used": used, "usable": usable,
            "occupancy": round(used * 100 / usable, 1) if usable else 0,
        })

    subnet_stats.sort(key=lambda x: -x["occupancy"])

    recent = (db.query(CollectLog, Switch.name)
              .join(Switch, CollectLog.switch_id == Switch.id)
              .order_by(CollectLog.id.desc()).limit(8).all())

    return {
        "subnet_count": len(subnets),
        "switch_count": len(switches),
        "arp_entry_count": arp_count,
        "record_count": record_count,
        "totals": {
            "usable": usable_total, "used": used_total,
            "free": usable_total - used_total,
            "occupancy": round(used_total * 100 / usable_total, 1)
            if usable_total else 0,
        },
        "subnets": subnet_stats[:8],
        "recent_collects": [{
            "switch_name": name, "ok": bool(lg.ok), "message": lg.message,
            "entry_count": lg.entry_count, "duration_ms": lg.duration_ms,
            "created_at": _fmt(lg.created_at),
        } for lg, name in recent],
    }


@router.get("/alerts")
def alerts(db: Session = Depends(get_db), _=Depends(require_db),
           me=Depends(require_user)):
    """运行告警：IP 冲突 + 已登记设备离线（曾有 ARP 记录、当前不在线）。"""
    now = datetime.now()

    nets = []
    for sn in db.query(Subnet).all():
        try:
            nets.append((sn.id, sn.name, ipaddress.ip_network(sn.cidr)))
        except ValueError:
            pass

    def _subnet_of(ip_str):
        try:
            addr = ipaddress.IPv4Address(ip_str)
        except ValueError:
            return None
        for sid, name, net in nets:
            if addr in net:
                return {"id": sid, "name": name}
        return None

    # —— IP 冲突：在线条目中同一 IP 指向多个 MAC ——
    macs_by_ip = {}
    for ip, mac, sw_name in (db.query(ArpEntry.ip, ArpEntry.mac, Switch.name)
                             .join(Switch, ArpEntry.switch_id == Switch.id)
                             .filter(ArpEntry.online.is_(True)).all()):
        if mac:
            macs_by_ip.setdefault(ip, {}).setdefault(mac, set()).add(sw_name)
    conflicts = [{
        "ip": ip, "subnet": _subnet_of(ip),
        "macs": [{"mac": mac, "vendor": vendor_of(mac),
                  "switches": sorted(sws)}
                 for mac, sws in sorted(macs.items())],
    } for ip, macs in sorted(macs_by_ip.items()) if len(macs) > 1]

    # —— 已登记设备离线：registered 且有 ARP 历史但当前全部不在线 ——
    online_ips = set(macs_by_ip)
    arp_last = {}
    for ip, last in db.query(ArpEntry.ip, ArpEntry.last_seen_at).all():
        if last is None:
            continue
        prev = arp_last.get(ip)
        if prev is None or last > prev:
            arp_last[ip] = last
    offline = []
    for r in (db.query(IpRecord).filter(IpRecord.status == "registered")
              .order_by(IpRecord.ip).all()):
        if r.ip in online_ips or r.ip not in arp_last:
            continue  # 在线，或从未在线过（无离线依据）
        hours = round((now - arp_last[r.ip]).total_seconds() / 3600, 1)
        offline.append({
            "ip": r.ip, "hostname": r.hostname, "description": r.description,
            "last_seen_at": _fmt(arp_last[r.ip]), "offline_hours": hours,
            "subnet": _subnet_of(r.ip),
        })
    offline.sort(key=lambda x: -x["offline_hours"])

    # —— 端口状态变化(最近 24 小时,展示最新 10 条) ——
    day_ago = now - timedelta(hours=24)
    pev_q = (db.query(PortEvent)
             .filter(PortEvent.occurred_at >= day_ago))
    pev_total = pev_q.count()
    pev_rows = (pev_q.order_by(PortEvent.occurred_at.desc(), PortEvent.id.desc())
                .limit(10).all())
    note_map = {}
    if pev_rows:
        keys = {(p.switch_id, p.ifname) for p in pev_rows}
        for sid, ifname, remark in db.query(PortNote.switch_id, PortNote.ifname,
                                            PortNote.remark).all():
            if (sid, ifname) in keys:
                note_map[(sid, ifname)] = remark
    port_events = [{
        "switch_id": p.switch_id, "switch_name": p.switch_name,
        "ifname": p.ifname, "old_link": p.old_link, "new_link": p.new_link,
        "occurred_at": _fmt(p.occurred_at),
        "remark": note_map.get((p.switch_id, p.ifname)) or "",
    } for p in pev_rows]

    return {"generated_at": _fmt(now),
            "counts": {"conflicts": len(conflicts), "offline": len(offline),
                       "port_events": pev_total},
            "conflicts": conflicts, "offline": offline,
            "port_events": port_events}


@router.get("/notifications")
def notifications(page: int = 1, size: int = 10, db: Session = Depends(get_db),
                  _=Depends(require_db), me=Depends(require_user)):
    """设备上下线通知：最近 24 小时的上线 / 离线事件，分页（默认每页 10 条）。

    事件由采集流程自动记录（仅状态变化，不记心跳），
    条目形如「XX交换机的XXIP 备注 最近上线/离线时间XX」。
    """
    page = max(1, page)
    size = max(1, min(size, 100))
    day_ago = datetime.now() - timedelta(hours=24)
    base = (db.query(ArpEvent)
            .filter(ArpEvent.event.in_(("online", "offline")),
                    ArpEvent.occurred_at >= day_ago))
    total = base.count()
    events = (base.order_by(ArpEvent.occurred_at.desc(), ArpEvent.id.desc())
              .offset((page - 1) * size).limit(size).all())

    nets = []
    for sn in db.query(Subnet).all():
        try:
            nets.append((sn.id, ipaddress.ip_network(sn.cidr)))
        except ValueError:
            pass

    def _subnet_of(ip_str):
        try:
            addr = ipaddress.IPv4Address(ip_str)
        except ValueError:
            return None
        for sid, net in nets:
            if addr in net:
                return {"id": sid}
        return None

    # 备注 = 登记信息（主机名，缺省描述）
    ips = {e.ip for e in events}
    remarks = {}
    if ips:
        for r in db.query(IpRecord).filter(IpRecord.ip.in_(ips),
                                           IpRecord.status != "free").all():
            remarks[r.ip] = r.hostname or r.description or ""

    return {"generated_at": _fmt(datetime.now()),
            "window_hours": 24,
            "total": total, "page": page,
            "pages": (total + size - 1) // size,
            "items": [{
                "ip": e.ip, "event": e.event,          # online / offline
                "switch_name": e.switch_name,
                "mac": e.mac,
                "vendor": vendor_of(e.mac) if e.mac else None,
                "remark": remarks.get(e.ip) or "",
                "occurred_at": _fmt(e.occurred_at),
                "subnet": _subnet_of(e.ip),
            } for e in events]}


@router.get("/mac-changes")
def mac_changes(show_all: bool = False, db: Session = Depends(get_db),
                _=Depends(require_db), me=Depends(require_user)):
    """MAC 换 IP 提醒：两次采集之间同一 MAC 从 A 挪到 B（疑似手动改 IP）。

    默认只返回未确认记录（仪表盘提示用）；show_all=1 返回全部含已确认（审计）。
    """
    q = db.query(MacIpChange)
    if not show_all:
        q = q.filter(MacIpChange.confirmed.is_(False))
    rows = (q.order_by(MacIpChange.occurred_at.desc(), MacIpChange.id.desc())
            .limit(200).all())

    nets = []
    for sn in db.query(Subnet).all():
        try:
            nets.append((sn.id, ipaddress.ip_network(sn.cidr)))
        except ValueError:
            pass

    def _subnet_of(ip_str):
        try:
            addr = ipaddress.IPv4Address(ip_str)
        except ValueError:
            return None
        for sid, net in nets:
            if addr in net:
                return {"id": sid}
        return None

    ips = {r.new_ip for r in rows} | {r.old_ip for r in rows}
    remarks = {}
    if ips:
        for rec in db.query(IpRecord).filter(IpRecord.ip.in_(ips),
                                             IpRecord.status != "free").all():
            remarks[rec.ip] = rec.hostname or rec.description or ""

    return {"counts": {"pending": sum(1 for r in rows if not r.confirmed)},
            "items": [{
                "id": r.id, "mac": r.mac,
                "vendor": vendor_of(r.mac) if r.mac else None,
                "old_ip": r.old_ip, "new_ip": r.new_ip, "vlan": r.vlan,
                "switch_name": r.switch_name,
                "occurred_at": _fmt(r.occurred_at),
                "confirmed": bool(r.confirmed),
                "confirmed_at": _fmt(r.confirmed_at),
                "confirmed_by": r.confirmed_by,
                "remark": remarks.get(r.new_ip) or "",
                "subnet": _subnet_of(r.new_ip),
            } for r in rows]}


@router.post("/mac-changes/{cid}/confirm")
def confirm_mac_change(cid: int, db: Session = Depends(get_db),
                       _=Depends(require_db), me=Depends(require_operator)):
    """手动确认一条改 IP 提醒：确认后不再在仪表盘提示（记录保留备查）。"""
    row = db.get(MacIpChange, cid)
    if row is None:
        raise ApiError(404, "NOT_FOUND", "该改 IP 记录不存在")
    if not row.confirmed:
        row.confirmed = True
        row.confirmed_at = datetime.now()
        row.confirmed_by = me.username
        db.commit()
    return {"ok": True, "id": cid, "confirmed_by": me.username}
