# -*- coding: utf-8 -*-
"""子网管理路由：CRUD、16×16 IP 网格数据、IP 登记维护、CSV 导出。"""
import csv
import io
import ipaddress
import json
from typing import Optional

from fastapi import APIRouter, Depends, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from .. import audit
from ..deps import require_db, require_operator, require_user
from ..errors import ApiError
from ..models import ArpEntry, ArpEvent, IpField, IpRecord, Subnet, Switch
from ..oui import vendor_of
from ..security import csv_safe

router = APIRouter(prefix="/api/subnets", tags=["subnets"])

STATUS_CN = {"free": "空闲", "in_use": "在线占用", "registered": "已登记",
             "reserved": "已保留", "special": "网络/广播地址",
             "offline": "离线（曾在线）"}


class SubnetBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    cidr: str = Field(..., min_length=7)
    gateway: Optional[str] = Field(None, max_length=64)
    description: Optional[str] = Field(None, max_length=255)


class IpUpdateBody(BaseModel):
    status: str = Field(..., description="registered / reserved / free")
    hostname: Optional[str] = Field(None, max_length=128)
    description: Optional[str] = Field(None, max_length=255)
    fields: Optional[dict] = Field(None, description="扩展字段值 {key: value}")


class BulkIpBody(BaseModel):
    action: str = Field(..., description="register / reserve / free")
    ips: list[str] = Field(..., min_length=1, max_length=500)
    hostname: Optional[str] = Field(None, max_length=128)
    description: Optional[str] = Field(None, max_length=255)
    fields: Optional[dict] = None


def _norm_net(cidr: str) -> ipaddress.IPv4Network:
    try:
        net = ipaddress.ip_network(cidr.strip(), strict=False)
    except ValueError:
        raise ApiError(400, "BAD_CIDR", "网段格式不正确，示例：192.168.1.0/24")
    if net.version != 4:
        raise ApiError(400, "BAD_CIDR", "仅支持 IPv4 网段")
    if not (20 <= net.prefixlen <= 24):
        raise ApiError(400, "BAD_MASK",
                       "掩码仅支持 /20 ~ /24（每个 /24 块以 16×16 网格展示）")
    return net


def _fmt(t) -> Optional[str]:
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else None


def _get_subnet(db: Session, sid: int) -> Subnet:
    sn = db.get(Subnet, sid)
    if sn is None:
        raise ApiError(404, "NOT_FOUND", "子网不存在")
    return sn


def _build_grid(db: Session, subnet: Subnet) -> dict:
    """计算子网内全部 IP 的状态，按 /24 块组织（每块 16×16）。

    状态优先级：网络/广播 > 在线占用 > 已保留 > 已登记 > 离线 > 空闲。
    离线 = ARP 历史中出现过、最近一次采集未在线（红色显示，不清除）。
    """
    net = ipaddress.ip_network(subnet.cidr)

    arp_map = {}
    rows = db.execute(
        select(ArpEntry, Switch.name)
        .join(Switch, ArpEntry.switch_id == Switch.id)
        .order_by(ArpEntry.online.desc(), ArpEntry.collected_at.desc())
    ).all()
    for e, sw_name in rows:
        try:
            if ipaddress.IPv4Address(e.ip) not in net:
                continue
        except ValueError:
            continue
        arp_map.setdefault(e.ip, []).append({
            "mac": e.mac, "vlan": e.vlan, "interface": e.interface,
            "switch_name": sw_name, "collected_at": _fmt(e.collected_at),
            "online": bool(e.online), "last_seen_at": _fmt(e.last_seen_at),
            "vendor": vendor_of(e.mac),
        })

    fdefs = (db.query(IpField).filter(IpField.enabled.is_(True))
             .order_by(IpField.sort, IpField.id).all())

    def _rec_payload(rec):
        if rec is None:
            return None
        try:
            extra = json.loads(rec.extra) if rec.extra else {}
        except Exception:
            extra = {}
        return {"status": rec.status, "hostname": rec.hostname,
                "description": rec.description,
                "fields": {f.key: (extra.get(f.key) or "") for f in fdefs}}

    rec_map = {r.ip: r for r in
               db.query(IpRecord).filter(IpRecord.subnet_id == subnet.id).all()}

    # 跨子网导航数据:(交换机, VLAN, 子网) -> 地址数,前端据此在网格视图内
    # 直接切换交换机 / VLAN,数据不在当前子网时跳转到对应子网
    nets = []
    for sn in db.query(Subnet).all():
        try:
            nets.append((sn.id, ipaddress.ip_network(sn.cidr)))
        except ValueError:
            pass
    flows = {}
    for e, sw_name in rows:
        try:
            addr = ipaddress.IPv4Address(e.ip)
        except ValueError:
            continue
        for sid, sn_net in nets:
            if addr in sn_net:
                key = (sw_name, e.vlan or "", sid)
                flows[key] = flows.get(key, 0) + 1
                break
    nav = {"flows": [{"switch": k[0], "vlan": k[1], "subnet": k[2], "count": v}
                     for k, v in sorted(flows.items(),
                                        key=lambda kv: -kv[1])]}

    blocks, used_total, usable_total, conflict_total = [], 0, 0, 0
    for sub24 in net.subnets(new_prefix=24):
        base = int(sub24.network_address)
        cells, used = [], 0
        for i in range(256):
            ip = str(ipaddress.IPv4Address(base + i))
            arps = arp_map.get(ip, [])
            rec = rec_map.get(ip)
            # IP 冲突:当前在线的 ARP 条目指向多个不同 MAC
            online_macs = {a["mac"] for a in arps if a["online"] and a["mac"]}
            conflict = len(online_macs) > 1
            if i in (0, 255):
                status = "special"
            elif any(a["online"] for a in arps):
                status = "in_use"
            elif rec is not None and rec.status == "reserved":
                status = "reserved"
            elif rec is not None and rec.status == "registered":
                status = "registered"
            elif arps:
                status = "offline"
            else:
                status = "free"
            if status != "special":
                usable_total += 1
                if status != "free":
                    used += 1
            conflict_total += 1 if conflict else 0
            cells.append({
                "ip": ip, "label": str(i), "status": status,
                "is_gateway": bool(subnet.gateway and subnet.gateway == ip),
                "conflict": conflict,
                "arp": arps,
                "record": _rec_payload(rec),
            })
        used_total += used
        blocks.append({"network": str(sub24), "used": used, "usable": 254,
                       "cells": cells})

    return {
        "subnet": {
            "id": subnet.id, "name": subnet.name, "cidr": subnet.cidr,
            "gateway": subnet.gateway, "description": subnet.description,
        },
        "totals": {"usable": usable_total, "used": used_total,
                   "occupancy": round(used_total * 100 / usable_total, 1)
                   if usable_total else 0,
                   "conflicts": conflict_total},
        "blocks": blocks,
        "fields": [{"key": f.key, "label": f.label} for f in fdefs],
        "nav": nav,
    }


@router.get("")
def list_subnets(db: Session = Depends(get_db), _=Depends(require_db),
                 me=Depends(require_user)):
    subnets = db.query(Subnet).order_by(Subnet.id).all()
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

    items = []
    for sn in subnets:
        net = ipaddress.ip_network(sn.cidr)
        blocks = 2 ** (24 - net.prefixlen)
        usable = blocks * 254
        lo, hi = int(net.network_address), int(net.broadcast_address)
        in_arp = {i for i in arp_online if lo <= i <= hi}
        in_off = {i for i in arp_offline if lo <= i <= hi} - in_arp
        reg = rec_ints.get(sn.id, set()) - in_arp - in_off
        reg = {i for i in reg if lo <= i <= hi}
        used = len(in_arp | in_off | reg)
        items.append({
            "id": sn.id, "name": sn.name, "cidr": sn.cidr,
            "gateway": sn.gateway, "description": sn.description,
            "usable": usable, "used": used, "free": usable - used,
            "arp_online": len(in_arp), "arp_offline": len(in_off),
            "occupancy": round(used * 100 / usable, 1) if usable else 0,
            "created_at": _fmt(sn.created_at),
        })
    return {"items": items}


def _clean_gateway(raw: Optional[str], net: ipaddress.IPv4Network) -> Optional[str]:
    """校验并规范化网关地址；为空返回 None。"""
    if not raw:
        return None
    try:
        gw = str(ipaddress.IPv4Address(raw.strip()))
    except ValueError:
        raise ApiError(400, "BAD_GATEWAY", "网关地址格式不正确")
    if ipaddress.IPv4Address(gw) not in net:
        raise ApiError(400, "BAD_GATEWAY", "网关不在网段范围内")
    return gw


@router.post("")
def create_subnet(body: SubnetBody, db: Session = Depends(get_db),
                   _=Depends(require_db), me=Depends(require_operator)):
    net = _norm_net(body.cidr)
    cidr = str(net)
    if db.query(Subnet).filter(Subnet.cidr == cidr).count():
        raise ApiError(400, "DUP_CIDR", "该网段已存在")
    sn = Subnet(name=body.name.strip(), cidr=cidr,
                gateway=_clean_gateway(body.gateway, net),
                description=body.description)
    db.add(sn)
    db.commit()
    audit.log("subnet.create", user=me, target=cidr, detail={"name": sn.name})
    return {"ok": True, "id": sn.id}


@router.put("/{sid}")
def update_subnet(sid: int, body: SubnetBody, db: Session = Depends(get_db),
                   _=Depends(require_db), me=Depends(require_operator)):
    """编辑子网名称 / 网关 / 描述（网段本身不可修改）。"""
    sn = _get_subnet(db, sid)
    net = _norm_net(body.cidr)
    if str(net) != sn.cidr:
        raise ApiError(400, "CIDR_IMMUTABLE", "网段创建后不可修改")
    sn.name = body.name.strip()
    sn.gateway = _clean_gateway(body.gateway, net)
    sn.description = body.description
    db.commit()
    audit.log("subnet.update", user=me, target=sn.cidr, detail={"name": sn.name})
    return {"ok": True}


@router.get("/tree")
def subnets_by_switch(db: Session = Depends(get_db), _=Depends(require_db),
                      me=Depends(require_user)):
    """按交换机分组的浏览视图：每台交换机下展示其 ARP 中发现的 VLAN 及关联网段。

    只统计 online 条目（最新一轮采集上报的地址）：ARP 表是"历史保留"设计,
    消失的地址仅标记 offline 不删除,若不过滤,早已不存在的 VLAN 会一直
    残留在视图中、地址数也虚高(离线行保留的是当时的 VLAN 归属)。
    """
    from .. import collector

    switches = db.query(Switch).order_by(Switch.id).all()
    subnets = db.query(Subnet).order_by(Subnet.id).all()
    nets = []
    for sn in subnets:
        try:
            nets.append((sn, ipaddress.ip_network(sn.cidr)))
        except ValueError:
            continue
    by_id = {sn.id: sn for sn, _ in nets}

    def _find_subnet(ip_str: str):
        try:
            addr = ipaddress.IPv4Address(ip_str)
        except ValueError:
            return None
        for sn, net in nets:
            if addr in net:
                return sn
        return None

    covered = set()
    switch_groups = []
    for sw in switches:
        vlan_ips = {}
        for e in db.query(ArpEntry).filter(
                ArpEntry.switch_id == sw.id,
                ArpEntry.online.is_(True)).all():
            vlan_ips.setdefault(e.vlan or "", set()).add(e.ip)
        vlans = []
        for vlan, ips in vlan_ips.items():
            sub_hits, unmanaged = {}, 0
            for ip in ips:
                sn = _find_subnet(ip)
                if sn is None:
                    unmanaged += 1
                else:
                    sub_hits[sn.id] = sub_hits.get(sn.id, 0) + 1
                    covered.add(sn.id)
            vlans.append({
                "vlan": vlan,
                "count": len(ips),
                "unmanaged": unmanaged,
                "subnets": [{"id": sid, "name": by_id[sid].name, "cidr": by_id[sid].cidr,
                             "matched": cnt}
                            for sid, cnt in sorted(sub_hits.items())],
            })
        vlans.sort(key=lambda v: (0, int(v["vlan"])) if v["vlan"].isdigit() else (1, 0))
        switch_groups.append({
            "id": sw.id, "name": sw.name, "ip": sw.ip, "port": sw.port,
            "vendor": sw.vendor,
            "vendor_label": collector.VENDORS.get(sw.vendor, sw.vendor),
            "enabled": bool(sw.enabled),
            "arp_total": sum(len(s) for s in vlan_ips.values()),
            "last_collect_at": _fmt(sw.last_collect_at),
            "last_ok": None if sw.last_ok is None else bool(sw.last_ok),
            "vlans": vlans,
        })

    orphan_subnets = [{"id": sn.id, "name": sn.name, "cidr": sn.cidr,
                       "gateway": sn.gateway}
                      for sn, _ in nets if sn.id not in covered]
    return {"switches": switch_groups, "orphan_subnets": orphan_subnets}


@router.get("/{sid}/grid")
def subnet_grid(sid: int, db: Session = Depends(get_db),
                _=Depends(require_db), me=Depends(require_user)):
    return _build_grid(db, _get_subnet(db, sid))


@router.post("/{sid}/ips/bulk")
def bulk_update_ips(sid: int, body: BulkIpBody,
                    db: Session = Depends(get_db),
                    _=Depends(require_db), me=Depends(require_operator)):
    """批量登记 / 保留 / 释放地址；逐条返回结果，非法 IP 不影响其他行。"""
    if body.action not in ("register", "reserve", "free"):
        raise ApiError(400, "BAD_ACTION",
                       "批量操作仅支持 register / reserve / free")
    subnet = _get_subnet(db, sid)
    net = ipaddress.ip_network(subnet.cidr)
    seen, ips, failed = set(), [], []
    for raw in body.ips:
        try:
            addr = ipaddress.IPv4Address(str(raw).strip())
        except ValueError:
            failed.append({"ip": str(raw), "reason": "IP 格式不正确"})
            continue
        if addr not in net:
            failed.append({"ip": str(addr), "reason": "不在本子网内"})
            continue
        if addr in (net.network_address, net.broadcast_address):
            failed.append({"ip": str(addr), "reason": "网络/广播地址不可登记"})
            continue
        s = str(addr)
        if s not in seen:
            seen.add(s)
            ips.append(s)

    records = {r.ip: r for r in
               db.query(IpRecord).filter(IpRecord.subnet_id == sid,
                                         IpRecord.ip.in_(ips)).all()}
    ok = 0
    for ip in ips:
        rec = records.get(ip)
        if body.action == "free":
            if rec is not None:
                db.delete(rec)
                ok += 1
            continue
        if rec is None:
            rec = IpRecord(subnet_id=sid, ip=ip,
                           status="reserved" if body.action == "reserve"
                           else "registered")
            db.add(rec)
            records[ip] = rec
        else:
            rec.status = ("reserved" if body.action == "reserve"
                          else "registered")
        if body.hostname is not None:
            rec.hostname = body.hostname.strip() or None
        if body.description is not None:
            rec.description = body.description.strip() or None
        if body.fields:
            try:
                extra = json.loads(rec.extra) if rec.extra else {}
            except Exception:
                extra = {}
            for k, v in body.fields.items():
                vv = str(v).strip() if v is not None else ""
                if vv:
                    extra[str(k)] = vv
                else:
                    extra.pop(str(k), None)
            rec.extra = json.dumps(extra, ensure_ascii=False) if extra else None
        ok += 1
    db.commit()
    audit.log("subnet.bulk_ips", user=me, target=str(sid),
              detail={"action": body.action, "ok": ok,
                      "count": len(ips), "failed": failed})
    return {"ok": ok, "count": len(ips), "failed": failed,
            "action": body.action, "subnet_id": sid}


@router.patch("/{sid}/ips/{ip}")
def update_ip(sid: int, ip: str, body: IpUpdateBody,
              db: Session = Depends(get_db), _=Depends(require_db),
              me=Depends(require_operator)):
    subnet = _get_subnet(db, sid)
    net = ipaddress.ip_network(subnet.cidr)
    try:
        addr = ipaddress.IPv4Address(ip.strip())
    except ValueError:
        raise ApiError(400, "BAD_IP", "IP 地址格式不正确")
    if addr not in net:
        raise ApiError(400, "IP_NOT_IN_SUBNET", "该 IP 不在子网范围内")
    if body.status not in ("registered", "reserved", "free"):
        raise ApiError(400, "BAD_STATUS", "状态仅支持 registered / reserved / free")

    rec = db.query(IpRecord).filter(IpRecord.subnet_id == sid,
                                    IpRecord.ip == str(addr)).first()
    if body.status == "free":
        if rec is not None:
            db.delete(rec)
        db.commit()
        return {"ok": True}
    if rec is None:
        rec = IpRecord(subnet_id=sid, ip=str(addr), status=body.status)
        db.add(rec)
    rec.status = body.status
    rec.hostname = (body.hostname or "").strip() or None
    rec.description = (body.description or "").strip() or None
    # 扩展字段合并进 extra JSON;空值清除
    try:
        extra = json.loads(rec.extra) if rec.extra else {}
    except Exception:
        extra = {}
    if body.fields is not None:
        for k, v in (body.fields or {}).items():
            vv = str(v).strip() if v is not None else ""
            if vv:
                extra[str(k)] = vv
            else:
                extra.pop(str(k), None)
    rec.extra = json.dumps(extra, ensure_ascii=False) if extra else None
    db.commit()
    return {"ok": True}


@router.delete("/{sid}/ips/{ip}")
def clear_ip(sid: int, ip: str, db: Session = Depends(get_db), _=Depends(require_db),
             me=Depends(require_operator)):
    """清除离线地址：删除该 IP 的离线 ARP 记录、登记信息与上下线历史，地址恢复为空闲。

    典型场景：使用人离职、设备撤走后地址长期显示离线（红色）。
    仅对当前离线的地址开放——在线地址下一轮采集就会重新出现，清除只会
    丢掉首次发现时间并多记一条"上线"事件。
    """
    from .switches import _collect_lock

    subnet = _get_subnet(db, sid)
    net = ipaddress.ip_network(subnet.cidr)
    try:
        addr = ipaddress.IPv4Address(ip.strip())
    except ValueError:
        raise ApiError(400, "BAD_IP", "IP 地址格式不正确")
    if addr not in net:
        raise ApiError(400, "IP_NOT_IN_SUBNET", "该 IP 不在子网范围内")
    ip_str = str(addr)

    # 与采集互斥：避免清除和"标记离线 / 重新上线"的 upsert 交错执行
    with _collect_lock:
        entries = db.query(ArpEntry).filter(ArpEntry.ip == ip_str).all()
        if not entries:
            raise ApiError(404, "NO_RECORD", "该地址没有离线记录")
        if any(e.online for e in entries):
            raise ApiError(409, "IP_ONLINE", "该地址当前在线，不能清除")
        rec = db.query(IpRecord).filter(IpRecord.subnet_id == sid,
                                        IpRecord.ip == ip_str).first()
        events = db.query(ArpEvent).filter(ArpEvent.ip == ip_str).all()
        for row in entries + events:
            db.delete(row)
        if rec is not None:
            db.delete(rec)
        db.commit()
    return {"ok": True,
            "cleared": {"arp": len(entries), "events": len(events),
                        "record": rec is not None}}


@router.get("/{sid}/export")
def export_subnet(sid: int, db: Session = Depends(get_db),
                  _=Depends(require_db), me=Depends(require_user)):
    grid = _build_grid(db, _get_subnet(db, sid))
    fdefs = grid["fields"]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["IP", "状态", "冲突", "MAC", "厂商", "VLAN", "接口", "来源交换机",
                     "采集时间", "在线状态", "最近在线", "主机名", "描述"]
                    + [f["label"] for f in fdefs])
    for block in grid["blocks"]:
        for c in block["cells"]:
            arp = c["arp"][0] if c["arp"] else {}
            rec = c["record"] or {}
            fields = (rec.get("fields") or {})
            writer.writerow([
                c["ip"], STATUS_CN.get(c["status"], c["status"]),
                "⚠ 冲突" if c.get("conflict") else "",
                arp.get("mac") or "", arp.get("vendor") or "",
                arp.get("vlan") or "",
                arp.get("interface") or "", arp.get("switch_name") or "",
                arp.get("collected_at") or "",
                "在线" if arp.get("online") else ("离线" if arp else ""),
                arp.get("last_seen_at") or "",
                csv_safe(rec.get("hostname")), csv_safe(rec.get("description")),
            ] + [csv_safe(fields.get(f["key"])) for f in fdefs])
    return Response(
        content="\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 "attachment; filename=subnet-{}.csv".format(sid)},
    )


@router.delete("/{sid}")
def delete_subnet(sid: int, db: Session = Depends(get_db), _=Depends(require_db),
                   me=Depends(require_operator)):
    sn = _get_subnet(db, sid)
    db.delete(sn)
    db.commit()
    audit.log("subnet.delete", user=me, target=sn.cidr,
              detail={"name": sn.name})
    return {"ok": True}


@router.post("/import")
async def import_records(file: UploadFile, db: Session = Depends(get_db),
                         _=Depends(require_db), me=Depends(require_operator),
                         preview: bool = False):
    """CSV 批量导入 IP 登记信息。

    兼容本系统导出的 CSV(IP/状态/主机名/描述/字段列),非登记列自动忽略。
    状态列支持:已登记/已保留/registered/reserved,默认已登记。
    IP 必须落在某个已登记子网内;字段留空则不覆盖已有值。
    """
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gbk", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        raise ApiError(400, "EMPTY_CSV", "CSV 文件为空")

    fdefs = (db.query(IpField).filter(IpField.enabled.is_(True))
             .order_by(IpField.sort, IpField.id).all())
    # 列名 → 下标:IP 必需;主机名/描述/状态;字段按 label 或 key 匹配
    head = [c.strip() for c in rows[0]]

    def _find(*names):
        for n in names:
            if n in head:
                return head.index(n)
        return None

    ip_col = _find("IP", "ip", "IP 地址")
    host_col = _find("主机名", "hostname")
    desc_col = _find("描述", "description")
    status_col = _find("状态", "status")
    if ip_col is None:
        raise ApiError(400, "NO_IP_COLUMN",
                       "CSV 缺少 IP 列(表头需含「IP」)")

    field_cols = {}
    for i, name in enumerate(head):
        for f in fdefs:
            if name in (f.label, f.key):
                field_cols[i] = f.key
                break

    nets = []
    for sn in db.query(Subnet).all():
        try:
            nets.append((sn.id, ipaddress.ip_network(sn.cidr)))
        except ValueError:
            pass

    def _find_subnet(ip: str):
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            return None
        for sid, net in nets:
            if addr in net:
                return sid
        return None

    ok_count, skipped, failed = 0, 0, []
    preview_items = []
    for lineno, row in enumerate(rows[1:], start=2):
        if len(row) <= ip_col:
            failed.append({"line": lineno, "ip": "", "reason": "列数不足"})
            continue
        ip = row[ip_col].strip()
        if not ip or ip.lower().startswith("#"):
            skipped += 1
            continue
        try:
            ip = str(ipaddress.IPv4Address(ip))
        except ValueError:
            failed.append({"line": lineno, "ip": ip, "reason": "IP 格式不正确"})
            continue
        sid = _find_subnet(ip)
        if sid is None:
            failed.append({"line": lineno, "ip": ip, "reason": "不在任何已登记子网内"})
            continue

        status_raw = (row[status_col].strip() if status_col is not None
                      and len(row) > status_col else "")
        status = {"已登记": "registered", "已保留": "reserved",
                  "registered": "registered", "reserved": "reserved",
                  "在线占用": "registered"}.get(status_raw, "registered")

        def _cell(col):
            return row[col].strip() if col is not None and len(row) > col else ""

        rec = db.query(IpRecord).filter(IpRecord.subnet_id == sid,
                                        IpRecord.ip == ip).first()
        if preview:
            preview_items.append({
                "line": lineno, "ip": ip,
                "action": "update" if rec else "create",
                "status": status,
                "subnet_id": sid,
            })
            ok_count += 1
            continue
        if rec is None:
            rec = IpRecord(subnet_id=sid, ip=ip, status=status)
            db.add(rec)
        rec.status = status
        if _cell(host_col):
            rec.hostname = _cell(host_col) or None
        if _cell(desc_col):
            rec.description = _cell(desc_col) or None
        try:
            extra = json.loads(rec.extra) if rec.extra else {}
        except Exception:
            extra = {}
        for col, key in field_cols.items():
            v = _cell(col)
            if v:
                extra[key] = v
        rec.extra = json.dumps(extra, ensure_ascii=False) if extra else None
        ok_count += 1

    if preview:
        return {"preview": True, "ok": ok_count, "skipped": skipped,
                "failed": failed, "items": preview_items,
                "create": sum(1 for x in preview_items if x["action"] == "create"),
                "update": sum(1 for x in preview_items if x["action"] == "update"),
                "fields": [{"key": f.key, "label": f.label} for f in fdefs]}
    db.commit()
    audit.log("subnet.import_csv", user=me,
              detail={"ok": ok_count, "skipped": skipped,
                      "failed": len(failed)})
    return {"ok": ok_count, "skipped": skipped, "failed": failed,
            "fields": [{"key": f.key, "label": f.label} for f in fdefs]}
