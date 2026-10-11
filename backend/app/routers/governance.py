# -*- coding: utf-8 -*-
"""数据治理:设备明细(在线完善登记)、登记率统计、离线超期清单。

"设备" = ARP 表中出现过的地址(全库去重,跨交换机聚合):
在线 = 任一表项在线;最近在线 = 各表项 last_seen_at 最大值;首次发现 = 最早采集时间。
登记 = 存在 ip_records 记录(registered / reserved)。离线超期 = 离线且最近在线
早于 N 天前(阈值可调,默认 30)。
设备量级为数百,直接内存聚合后过滤分页。
"""
import csv
import io
import ipaddress
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import require_db, require_user
from ..models import ArpEntry, IpField, IpRecord, Subnet
from ..oui import vendor_of
from ..security import csv_safe

router = APIRouter(prefix="/api/governance", tags=["governance"])


def _fmt(t):
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else None


def _ip_int(ip: str):
    try:
        return int(ipaddress.IPv4Address(ip))
    except ValueError:
        return None


def _build_rows(db: Session, now: datetime) -> list:
    nets = []
    for sn in db.query(Subnet).order_by(Subnet.id).all():
        try:
            nets.append((sn.id, sn.name, sn.cidr,
                         ipaddress.ip_network(sn.cidr)))
        except ValueError:
            pass

    fdefs = [(f.key, f.label) for f in
             (db.query(IpField).filter(IpField.enabled.is_(True))
              .order_by(IpField.sort, IpField.id).all())]

    import json as _json
    records = {}
    for r in db.query(IpRecord).filter(IpRecord.status != "free").all():
        try:
            extra = _json.loads(r.extra) if r.extra else {}
        except Exception:
            extra = {}
        records[r.ip] = {"status": r.status, "hostname": r.hostname,
                         "description": r.description,
                         "fields": {k: (extra.get(k) or "") for k, _ in fdefs}}

    by_ip = {}
    for e in db.query(ArpEntry).all():
        by_ip.setdefault(e.ip, []).append(e)

    rows = []
    for ip, ents in by_ip.items():
        i = _ip_int(ip)
        if i is None:
            continue
        subnet = next(({"id": sid, "name": name, "cidr": cidr}
                       for sid, name, cidr, net in nets
                       if ipaddress.IPv4Address(ip) in net), None)
        online = any(e.online for e in ents)
        main = next((e for e in ents if e.online), None) or max(
            ents, key=lambda e: e.last_seen_at or e.collected_at or now)
        first_seen = min((e.collected_at for e in ents if e.collected_at),
                         default=None)
        last_seen = max((e.last_seen_at or e.collected_at for e in ents),
                        default=None)
        sw_names = sorted({e.switch.name for e in ents
                           if e.switch and e.switch.name})
        rec = records.get(ip)
        off_days = (None if online or last_seen is None else
                    round((now - last_seen).total_seconds() / 86400, 1))
        rows.append({
            "ip": ip, "_i": i,
            "subnet": subnet,
            "online": online,
            "mac": main.mac, "vendor": vendor_of(main.mac) if main.mac else None,
            "vlan": main.vlan,
            "switches": sw_names,
            "first_seen": _fmt(first_seen),
            "last_seen": _fmt(last_seen),
            "offline_days": off_days,
            "registered": rec is not None,
            "record": rec or {"status": None, "hostname": None,
                              "description": None,
                              "fields": {k: "" for k, _ in fdefs}},
        })
    rows.sort(key=lambda r: (r["registered"],   # 未登记优先(治理主对象)
                             (r["subnet"] or {}).get("id", 1e9), r["_i"]))
    return rows, fdefs


def _filter_rows(rows: list, subnet_id: int = 0, reg: str = "all",
                 online: str = "all", keyword: str = "",
                 overdue_days: int = 0) -> list:
    kw = (keyword or "").strip().lower()
    out = []
    for r in rows:
        if subnet_id and (not r["subnet"] or r["subnet"]["id"] != subnet_id):
            continue
        if reg == "yes" and not r["registered"]:
            continue
        if reg == "no" and r["registered"]:
            continue
        if online == "up" and not r["online"]:
            continue
        if online == "down" and r["online"]:
            continue
        if overdue_days and (r["online"] or r["offline_days"] is None
                             or r["offline_days"] < overdue_days):
            continue
        if kw:
            hay = " ".join([r["ip"], r["mac"] or "", r["vendor"] or "",
                            r["vlan"] or "",
                            (r["record"].get("hostname") or ""),
                            (r["record"].get("description") or "")]
                           + list((r["record"].get("fields") or {}).values()))
            if kw not in hay.lower():
                continue
        out.append(r)
    return out


def _stats(db: Session, days: int) -> dict:
    now = datetime.now()
    rows, _ = _build_rows(db, now)
    devices = len(rows)
    registered = sum(1 for r in rows if r["registered"])
    online = sum(1 for r in rows if r["online"])
    overdue = [r for r in rows if not r["online"] and r["offline_days"] is not None
               and r["offline_days"] >= days]
    per = {}
    for r in rows:
        if not r["subnet"]:
            continue
        d = per.setdefault(r["subnet"]["id"],
                           {"subnet": r["subnet"], "devices": 0,
                            "registered": 0, "online": 0, "overdue": 0})
        d["devices"] += 1
        d["registered"] += 1 if r["registered"] else 0
        d["online"] += 1 if r["online"] else 0
        if r in overdue:
            d["overdue"] += 1
    subnets = sorted(per.values(), key=lambda d: -d["devices"])
    for d in subnets:
        d["rate"] = round(d["registered"] * 100 / d["devices"], 1) \
            if d["devices"] else 0
    return {"totals": {"devices": devices, "registered": registered,
                       "unregistered": devices - registered,
                       "online": online, "offline": devices - online,
                       "offline_overdue": len(overdue),
                       "rate": round(registered * 100 / devices, 1)
                       if devices else 0,
                       "overdue_days": days},
            "subnets": subnets}


@router.get("/stats")
def governance_stats(days: int = 30, db: Session = Depends(get_db),
                     _=Depends(require_db), me=Depends(require_user)):
    """登记率与离线超期总览(全局 + 分子网)。days 为超期阈值(天)。"""
    return _stats(db, max(1, min(days or 30, 365)))


@router.get("/ips")
def governance_ips(page: int = 1, size: int = 20, subnet_id: int = 0,
                   reg: str = "all", online: str = "all", keyword: str = "",
                   overdue_days: int = 0,
                   db: Session = Depends(get_db), _=Depends(require_db),
                   me=Depends(require_user)):
    """设备明细分页(未登记在前);filters: 子网 / 登记状态 / 在线状态 /
    关键词(IP/MAC/厂商/VLAN/主机名/字段值) / 离线超期天数。"""
    page = max(1, page)
    size = max(1, min(size, 100))
    rows, fdefs = _build_rows(db, datetime.now())
    rows = _filter_rows(rows, subnet_id, reg, online, keyword, overdue_days)
    total = len(rows)
    items = rows[(page - 1) * size: page * size]
    for r in items:
        r.pop("_i", None)
    return {"total": total, "page": page, "pages": (total + size - 1) // size,
            "fields": [{"key": k, "label": l} for k, l in fdefs],
            "items": items}


@router.get("/export")
def governance_export(subnet_id: int = 0, reg: str = "all", online: str = "all",
                      keyword: str = "", overdue_days: int = 0,
                      db: Session = Depends(get_db), _=Depends(require_db),
                      me=Depends(require_user)):
    """当前筛选结果导出 CSV(含 MAC/厂商/端口线索,便于线下完善登记)。"""
    rows, fdefs = _build_rows(db, datetime.now())
    rows = _filter_rows(rows, subnet_id, reg, online, keyword, overdue_days)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["IP", "子网", "VLAN", "在线状态", "MAC", "厂商", "来源交换机",
                "首次发现", "最近在线", "离线天数", "登记状态", "主机名", "描述"]
               + [l for _, l in fdefs])
    for r in rows:
        w.writerow([r["ip"], (r["subnet"] or {}).get("cidr", ""), r["vlan"] or "",
                    "在线" if r["online"] else "离线", r["mac"] or "",
                    r["vendor"] or "", "、".join(r["switches"]),
                    r["first_seen"] or "", r["last_seen"] or "",
                    r["offline_days"] if r["offline_days"] is not None else "",
                    "已登记" if r["registered"] else "未登记",
                    csv_safe(r["record"].get("hostname")),
                    csv_safe(r["record"].get("description"))]
                   + [csv_safe((r["record"].get("fields") or {}).get(k, ""))
                      for k, _ in fdefs])
    from urllib.parse import quote
    return Response(content="\ufeff" + buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition":
                             "attachment; filename*=UTF-8''{}".format(
                                 quote("governance.csv"))})
