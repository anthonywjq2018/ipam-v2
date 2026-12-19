# -*- coding: utf-8 -*-
"""交换机管理路由：CRUD、SSH 连接测试、ARP 采集、采集日志与表项查询。"""
import ipaddress
import re
import threading
import time
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import collector
from ..db import get_db
from .. import audit
from ..deps import require_db, require_operator, require_user
from ..errors import ApiError
from ..models import ArpEntry, CollectLog, Subnet, Switch
from ..oui import vendor_code_from_desc, vendor_code_from_mac, vendor_of
from ..security import decrypt_secret, encrypt_secret

router = APIRouter(prefix="/api/switches", tags=["switches"])

_collect_lock = threading.Lock()  # 手动采集与定时采集互斥,避免同机并发写


class SwitchCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    ip: str = Field(..., min_length=1)
    port: int = Field(22, ge=1, le=65535)
    vendor: str = Field("huawei")
    username: str = Field("", max_length=64)
    password: str = Field(..., description="SSH 密码")
    enabled: bool = True
    note: Optional[str] = Field(None, max_length=255)


class SwitchUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    ip: str = Field(..., min_length=1)
    port: int = Field(22, ge=1, le=65535)
    vendor: str = Field("huawei")
    username: str = Field("", max_length=64)
    password: Optional[str] = Field(None, description="留空表示不修改")
    enabled: bool = True
    note: Optional[str] = Field(None, max_length=255)


class SshTestBody(BaseModel):
    vendor: str
    ip: str
    port: int = 22
    username: str
    password: str


def _validate_vendor(vendor: str):
    if vendor not in collector.VENDORS:
        raise ApiError(400, "BAD_VENDOR",
                       "厂商仅支持：{}".format("/".join(collector.VENDORS.keys())))


def _ser(sw: Switch) -> dict:
    return {
        "id": sw.id,
        "name": sw.name,
        "ip": sw.ip,
        "port": sw.port,
        "vendor": sw.vendor,
        "vendor_label": collector.VENDORS.get(sw.vendor, sw.vendor),
        "username": sw.username,
        "has_password": bool(sw.password_enc),
        "enabled": bool(sw.enabled),
        "note": sw.note,
        "last_collect_at": sw.last_collect_at.strftime("%Y-%m-%d %H:%M:%S")
        if sw.last_collect_at else None,
        "last_ok": None if sw.last_ok is None else bool(sw.last_ok),
        "last_message": sw.last_message,
        "arp_count": len(sw.arp_entries),
        "arp_online": sum(1 for e in sw.arp_entries if e.online),
        "created_at": sw.created_at.strftime("%Y-%m-%d %H:%M:%S")
        if sw.created_at else None,
    }


def _get_switch(db: Session, sid: int) -> Switch:
    sw = db.get(Switch, sid)
    if sw is None:
        raise ApiError(404, "NOT_FOUND", "交换机不存在")
    return sw


_VLANIF_RE = re.compile(r"(?i)^vlan(?:if|-?interface)\d+$")


def _infer_gateway(entries: List[dict], net24: ipaddress.IPv4Network) -> Optional[str]:
    """接口形如 Vlanif30 / Vlan-interface30 的 ARP 表项通常是交换机自身网关地址，
    取该网段内数值最小的一个作为推断网关。"""
    cands = []
    for e in entries:
        iface = (e.get("interface") or "").strip()
        if not _VLANIF_RE.match(iface):
            continue
        try:
            addr = ipaddress.IPv4Address(e.get("ip") or "")
        except ValueError:
            continue
        if addr in net24:
            cands.append(addr)
    return str(min(cands)) if cands else None


def auto_create_subnets(db: Session, entries: List[dict], source: str) -> int:
    """采集完成后，把 ARP 覆盖到、但子网管理中尚未登记的 /24 网段自动建为子网。

    - 已被现有子网（含更大前缀如 /22）覆盖的网段自动跳过，不会重复
    - 网段内只有一个 VLAN 时命名为「VLAN N · 自动发现」，否则「自动发现 · 网段」
    - 网关尝试从本批 Vlanif 接口表项推断，推断不到留空
    只新增不提交，由调用方统一 commit；返回新建数量。
    """
    by_net = {}
    for e in entries:
        try:
            ipaddress.IPv4Address(e.get("ip") or "")
        except ValueError:
            continue
        net = ipaddress.ip_network("{}/24".format(e["ip"]), strict=False)
        slot = by_net.setdefault(net, set())
        if e.get("vlan"):
            slot.add(str(e["vlan"]))
    if not by_net:
        return 0

    existing = []
    for sn in db.query(Subnet).all():
        try:
            existing.append((sn, ipaddress.ip_network(sn.cidr)))
        except ValueError:
            pass

    def _vlan_key(v: str):
        return (0, int(v)) if v.isdigit() else (1, 0)

    created = 0
    for net24 in sorted(by_net, key=lambda n: int(n.network_address)):
        hit = next(((sn, net) for sn, net in existing if net24.overlaps(net)), None)
        if hit is not None:
            # 之前自动创建、网关留空的子网：若本批数据能推断出网关则补上
            sn = hit[0]
            if sn.gateway is None and sn.description and "自动创建" in sn.description:
                gw = _infer_gateway(entries, net24)
                if gw:
                    sn.gateway = gw
            continue
        vlans = sorted(by_net[net24], key=_vlan_key)
        name = ("VLAN {} · 自动发现".format(vlans[0]) if len(vlans) == 1
                else "自动发现 · {}".format(net24))
        sn = Subnet(
            name=name, cidr=str(net24),
            gateway=_infer_gateway(entries, net24),
            description="{} 采集后自动创建".format(source),
        )
        db.add(sn)
        existing.append((sn, net24))
        created += 1
    return created


@router.get("")
def list_switches(db: Session = Depends(get_db), _=Depends(require_db),
                  me=Depends(require_user)):
    switches = db.query(Switch).order_by(Switch.id).all()
    return {"items": [_ser(sw) for sw in switches]}


@router.post("")
def create_switch(body: SwitchCreate, db: Session = Depends(get_db),
                  _=Depends(require_db), me=Depends(require_operator)):
    _validate_vendor(body.vendor)
    if db.query(Switch).filter(Switch.name == body.name).count():
        raise ApiError(400, "DUP_NAME", "交换机名称已存在")
    sw = Switch(
        name=body.name.strip(), ip=body.ip.strip(), port=body.port,
        vendor=body.vendor, username=body.username.strip(),
        password_enc=encrypt_secret(body.password),
        enabled=body.enabled, note=body.note,
    )
    db.add(sw)
    db.commit()
    audit.log("switch.create", user=me, target=sw.name)
    return {"ok": True, "id": sw.id}


@router.put("/{sid}")
def update_switch(sid: int, body: SwitchUpdate, db: Session = Depends(get_db),
                  _=Depends(require_db), me=Depends(require_operator)):
    _validate_vendor(body.vendor)
    sw = _get_switch(db, sid)
    dup = db.query(Switch).filter(Switch.name == body.name, Switch.id != sid).count()
    if dup:
        raise ApiError(400, "DUP_NAME", "交换机名称已存在")
    sw.name, sw.ip, sw.port = body.name.strip(), body.ip.strip(), body.port
    sw.vendor, sw.username = body.vendor, body.username.strip()
    sw.enabled, sw.note = body.enabled, body.note
    if body.password:
        sw.password_enc = encrypt_secret(body.password)
    db.commit()
    audit.log("switch.update", user=me, target=sw.name)
    return {"ok": True}


@router.delete("/{sid}")
def delete_switch(sid: int, db: Session = Depends(get_db),
                  _=Depends(require_db), me=Depends(require_operator)):
    sw = _get_switch(db, sid)
    db.delete(sw)
    db.commit()
    audit.log("switch.delete", user=me, target=sw.name)
    return {"ok": True}


@router.post("/test")
def test_ssh(body: SshTestBody, _=Depends(require_db), me=Depends(require_operator)):
    _validate_vendor(body.vendor)
    try:
        banner = collector.test_ssh(body.vendor, body.ip.strip(), body.port,
                                    body.username, body.password)
        return {"ok": True, "message": "SSH 连接成功：{}".format(banner[:120])}
    except Exception as e:
        raise ApiError(400, "SSH_FAILED", "SSH 连接失败：{}".format(e))


@router.post("/{sid}/collect")
def collect_switch(sid: int, _=Depends(require_db), me=Depends(require_operator)):
    """立即采集该交换机 ARP 表（覆盖式升级：消失的地址保留并标记离线）。"""
    result = collect_switch_now(sid, source="手动")
    audit.log("switch.collect", user=me, target=str(sid))
    return result


def _apply_arp_upsert(db: Session, sw: Switch, entries: List[dict],
                      now: datetime) -> dict:
    """覆盖式升级该交换机的 ARP 表项：新地址插入；已有地址更新并标记在线；
    本次未出现的地址保留数据、翻转 online=False（不清除历史）。
    状态变化（首次出现 / 掉线 / 复活 / MAC 变更）写入 arp_events 时间线；
    同一 MAC 的旧地址被翻离线而新地址在线 → 记录 MacIpChange（疑似改 IP）。"""
    from ..models import ArpEvent, MacIpChange

    incoming = {e["ip"]: e for e in entries}
    existing = {r.ip: r for r in
                db.query(ArpEntry).filter(ArpEntry.switch_id == sw.id).all()}
    before_mac_ip = {}
    for r in existing.values():
        if r.online and r.mac:
            before_mac_ip.setdefault(r.mac, set()).add(r.ip)
    events = []

    def _ev(ip, event, mac, old_mac=None):
        events.append(ArpEvent(ip=ip, event=event, mac=mac, old_mac=old_mac,
                               switch_id=sw.id, switch_name=sw.name,
                               occurred_at=now))

    ip_changes = 0
    for ip, e in incoming.items():
        r = existing.get(ip)
        if r is not None:
            if r.mac and r.mac != e["mac"]:
                _ev(ip, "mac_change", e["mac"], old_mac=r.mac)
            if not r.online:
                _ev(ip, "online", e["mac"])
            r.mac, r.vlan, r.interface = e["mac"], e["vlan"], e["interface"]
            r.online = True
            r.last_seen_at = now
        else:
            db.add(ArpEntry(switch_id=sw.id, ip=ip, mac=e["mac"], vlan=e["vlan"],
                            interface=e["interface"], online=True,
                            collected_at=now, last_seen_at=now))
            _ev(ip, "online", e["mac"])
        # MAC 换 IP 检测:该 MAC 原先在线的其他地址本轮未上报(将翻离线)
        mac = e["mac"]
        if mac:
            old_ips = (before_mac_ip.get(mac) or set()) - {ip}
            if old_ips and not (old_ips & set(incoming)):
                dup = db.query(MacIpChange).filter(
                    MacIpChange.mac == mac, MacIpChange.new_ip == ip,
                    MacIpChange.confirmed.is_(False)).count()
                if not dup:
                    db.add(MacIpChange(mac=mac, old_ip=sorted(old_ips)[0],
                                       new_ip=ip, vlan=e["vlan"],
                                       switch_name=sw.name, occurred_at=now))
                    ip_changes += 1
    offline = 0
    for ip, r in existing.items():
        if ip not in incoming and r.online:
            r.online = False
            offline += 1
            _ev(ip, "offline", r.mac)
    if events:
        db.add_all(events)
    db.flush()  # autoflush=False,先落盘再统计总数
    total = (db.query(ArpEntry).filter(ArpEntry.switch_id == sw.id).count())
    return {"online": len(incoming), "offline": offline, "total": total,
            "events": len(events), "ip_changes": ip_changes}


def _apply_details(db: Session, sw: Switch, details: dict, now: datetime) -> int:
    """覆盖式更新端口状态 / MAC 地址表 / LLDP 邻居(每次采集以最新为准)。
    返回本轮检测到的端口状态变化数(up↔down 记入 port_events)。"""
    from ..models import LldpNeighbor, MacRow, PortEvent, SwitchPort

    old_links = {p.ifname: p.link for p in
                 db.query(SwitchPort).filter(SwitchPort.switch_id == sw.id).all()}
    lldp_rows, lldp_seen = [], set()
    for r in details.get("lldp") or []:   # 表上有 (交换机, 端口, 邻居名) 唯一约束
        key = (r["ifname"], r["neighbor_name"])
        if key not in lldp_seen:
            lldp_seen.add(key)
            lldp_rows.append(r)
    for model, rows, mk in (
        (SwitchPort, details.get("ports") or [],
         lambda r: SwitchPort(switch_id=sw.id, ifname=r["ifname"],
                              link=r.get("link") or "down", pvid=r.get("pvid"),
                              updated_at=now)),
        (MacRow, details.get("macs") or [],
         lambda r: MacRow(switch_id=sw.id, mac=r["mac"], vlan=r.get("vlan"),
                          ifname=r["ifname"], updated_at=now)),
        (LldpNeighbor, lldp_rows,
         lambda r: LldpNeighbor(switch_id=sw.id, ifname=r["ifname"],
                                neighbor_name=r["neighbor_name"],
                                neighbor_port=r.get("neighbor_port"),
                                neighbor_chassis=r.get("neighbor_chassis") or None,
                                neighbor_mgmt=r.get("neighbor_mgmt") or None,
                                neighbor_caps=r.get("neighbor_caps") or None,
                                neighbor_desc=(r.get("neighbor_desc") or "")[:255] or None,
                                updated_at=now)),
    ):
        if rows:
            db.query(model).filter(model.switch_id == sw.id).delete()
            db.add_all([mk(r) for r in rows])

    # 端口状态变化 → 告警事件(与上一轮比较,新端口不算变化)
    changes = 0
    for r in (details.get("ports") or []):
        old = old_links.get(r["ifname"])
        new = r.get("link") or "down"
        if old and old != new:
            db.add(PortEvent(switch_id=sw.id, switch_name=sw.name,
                             ifname=r["ifname"], old_link=old, new_link=new,
                             occurred_at=now))
            changes += 1
    return changes


def collect_switch_now(switch_id: int, source: str = "手动") -> dict:
    """采集单台交换机(手动 / 定时调度共用入口)。

    SSH 拉取 ARP + MAC 表 + LLDP 邻居 + 端口状态 → 历史保留式 ARP upsert
    → 覆盖式更新端口/接线数据 → 自动建网段 → 更新状态与日志。
    """
    from ..db import get_session_factory

    with _collect_lock:
        Session = get_session_factory()
        with Session() as db:
            sw = db.get(Switch, switch_id)
            if sw is None:
                raise ApiError(404, "NOT_FOUND", "交换机不存在")
            t0 = time.time()
            try:
                details = collector.collect_details({
                    "vendor": sw.vendor, "ip": sw.ip, "port": sw.port,
                    "username": sw.username, "password_enc": sw.password_enc,
                })
                entries = details["arp"]
            except Exception as e:
                msg = str(e)
                duration = int((time.time() - t0) * 1000)
                sw.last_collect_at = datetime.now()
                sw.last_ok = False
                sw.last_message = msg[:500]
                db.add(CollectLog(switch_id=sw.id, ok=False,
                                  message="[{}] {}".format(source, msg),
                                  entry_count=0, duration_ms=duration))
                db.commit()
                raise ApiError(502, "COLLECT_FAILED",
                               "采集失败：{}".format(msg[:300]))

            duration = int((time.time() - t0) * 1000)
            now = datetime.now()
            stat = _apply_arp_upsert(db, sw, entries, now)
            _apply_details(db, sw, details, now)
            created = auto_create_subnets(db, entries, sw.name)
            sw.last_collect_at = now
            sw.last_ok = True
            sw.last_message = "采集成功，在线 {} / 离线 {}".format(
                stat["online"], stat["offline"])
            if details.get("errors"):
                sw.last_message += "；附带采集失败：{}".format(
                    "；".join(details["errors"])[:200])
            if created:
                sw.last_message += "；自动创建 {} 个子网".format(created)
            db.add(CollectLog(switch_id=sw.id, ok=True,
                              message="[{}] {}".format(source, sw.last_message),
                              entry_count=stat["online"], duration_ms=duration))
            db.commit()
            return {"ok": True, "count": stat["online"], "offline": stat["offline"],
                    "created_subnets": created, "duration_ms": duration}


@router.get("/{sid}/logs")
def switch_logs(sid: int, db: Session = Depends(get_db),
                _=Depends(require_db), me=Depends(require_user)):
    _get_switch(db, sid)
    logs = (db.query(CollectLog)
            .filter(CollectLog.switch_id == sid)
            .order_by(CollectLog.id.desc()).limit(20).all())
    return {"items": [{
        "id": lg.id, "ok": bool(lg.ok), "message": lg.message,
        "entry_count": lg.entry_count, "duration_ms": lg.duration_ms,
        "created_at": lg.created_at.strftime("%Y-%m-%d %H:%M:%S"),
    } for lg in logs]}


@router.get("/{sid}/entries")
def switch_entries(sid: int, page: int = 1, size: int = 20, keyword: str = "",
                   db: Session = Depends(get_db), _=Depends(require_db),
                   me=Depends(require_user)):
    _get_switch(db, sid)
    q = db.query(ArpEntry).filter(ArpEntry.switch_id == sid)
    kw = keyword.strip().lower()
    if kw:
        like = "%{}%".format(kw)
        # 分列 LIKE(不用 concat:SQLite 无该函数,MySQL/SQLite 均兼容 ifnull)
        q = q.filter(or_(ArpEntry.ip.like(like),
                         func.ifnull(ArpEntry.mac, "").like(like),
                         func.ifnull(ArpEntry.vlan, "").like(like)))
    total = q.count()
    size = max(1, min(size, 100))
    page = max(1, page)
    items = (q.order_by(ArpEntry.online.desc(), ArpEntry.ip)
             .offset((page - 1) * size).limit(size).all())
    # 跨交换机冲突检测:本页在线条目中,同一 IP 在全库指向多个不同 MAC
    conflict_ips = set()
    online_ips = [e.ip for e in items if e.online]
    if online_ips:
        macs_by_ip = {}
        for ip, mac in db.execute(
            select(ArpEntry.ip, ArpEntry.mac)
            .where(ArpEntry.ip.in_(online_ips), ArpEntry.online.is_(True))
        ).all():
            if mac:
                macs_by_ip.setdefault(ip, set()).add(mac)
        conflict_ips = {ip for ip, ms in macs_by_ip.items() if len(ms) > 1}
    return {"total": total, "page": page, "size": size,
            "pages": (total + size - 1) // size, "items": [{
                "ip": e.ip, "mac": e.mac, "vlan": e.vlan, "interface": e.interface,
                "online": bool(e.online),
                "conflict": e.ip in conflict_ips,
                "vendor": vendor_of(e.mac),
                "collected_at": e.collected_at.strftime("%Y-%m-%d %H:%M:%S"),
                "last_seen_at": (e.last_seen_at.strftime("%Y-%m-%d %H:%M:%S")
                                 if e.last_seen_at else None),
            } for e in items]}


@router.get("/{sid}/ports")
def switch_ports(sid: int, db: Session = Depends(get_db),
                 _=Depends(require_db), me=Depends(require_user)):
    """端口视图 + 接线表:每个端口的 up/down、PVID、MAC 明细(含 IP/厂商/在线)、
    LLDP 邻居、用途备注。"""
    from ..models import LldpNeighbor, MacRow, PortNote, SwitchPort

    sw = _get_switch(db, sid)
    ports = (db.query(SwitchPort).filter(SwitchPort.switch_id == sid)
             .order_by(SwitchPort.ifname).all())
    macs = db.query(MacRow).filter(MacRow.switch_id == sid).all()
    lldp_rows = db.query(LldpNeighbor).filter(LldpNeighbor.switch_id == sid).all()
    notes = {n.ifname: n.remark for n in
             db.query(PortNote).filter(PortNote.switch_id == sid).all()}

    # MAC → ARP(IP/在线)反查:接线表里直接给出 端口 → IP。
    # 同一 MAC 可能出现在多台交换机的 ARP 表里,按 (IP, 在线) 去重
    mac_set = {m.mac for m in macs}
    arp_by_mac = {}
    if mac_set:
        for ip, mac, online in db.query(ArpEntry.ip, ArpEntry.mac, ArpEntry.online):
            if mac in mac_set:
                arp_by_mac.setdefault(mac, {})[(ip, bool(online))] = None

    lldp_by_port = {}
    for l in lldp_rows:
        lldp_by_port.setdefault(l.ifname, []).append(l)

    macs_by_port = {}
    for m in macs:
        macs_by_port.setdefault(m.ifname, []).append(m)

    def _port_key(p):
        # GE1/0/1 风格按 槽位/端口 数字排序
        nums = re.findall(r"\d+", p.ifname or "")
        return [int(n) for n in nums] if nums else [9999]

    items = []
    for p in sorted(ports, key=_port_key):
        rows = macs_by_port.get(p.ifname, [])
        mac_items = []
        for m in sorted(rows, key=lambda x: x.mac):
            arps = arp_by_mac.get(m.mac, {})
            mac_items.append({
                "mac": m.mac, "vlan": m.vlan, "vendor": vendor_of(m.mac),
                "ips": [{"ip": ip, "online": on} for ip, on in sorted(arps)],
            })
        neighbors = [{
            "name": l.neighbor_name, "port": l.neighbor_port,
            "chassis": l.neighbor_chassis or "", "mgmt": l.neighbor_mgmt or "",
            "caps": l.neighbor_caps or "", "desc": l.neighbor_desc or "",
            # 厂商:系统描述关键字优先,其次 Chassis MAC 的 OUI(都认不出则留空)
            "vendor_label": collector.VENDORS.get(
                vendor_code_from_desc(l.neighbor_desc)
                or vendor_code_from_mac(l.neighbor_chassis) or "")
            or vendor_of(l.neighbor_chassis) or "",
        } for l in lldp_by_port.get(p.ifname, [])]
        items.append({
            "ifname": p.ifname, "link": p.link, "pvid": p.pvid,
            "mac_count": len(rows), "macs": mac_items,
            "lldp": neighbors,
            "remark": notes.get(p.ifname) or "",
        })
    return {
        "switch": {"id": sw.id, "name": sw.name, "ip": sw.ip,
                   "vendor_label": collector.VENDORS.get(sw.vendor, sw.vendor)},
        "ports": items,
        "orphan_macs": [],  # 预留:不在任何已知端口的 MAC
        "totals": {"ports": len(items),
                   "up": sum(1 for i in items if i["link"] == "up"),
                   "lldp": len(lldp_rows), "macs": len(macs)},
    }


class PortNoteBody(BaseModel):
    ifname: str = Field(min_length=1, max_length=64)
    remark: str = Field(default="", max_length=200)


@router.put("/{sid}/ports/note")
def set_port_note(sid: int, body: PortNoteBody, db: Session = Depends(get_db),
                  _=Depends(require_db), me=Depends(require_operator)):
    """设置 / 清空端口用途备注(备注独立存放,采集覆盖端口表不影响)。"""
    from ..models import PortNote

    _get_switch(db, sid)
    ifname = body.ifname.strip()
    remark = body.remark.strip()
    row = (db.query(PortNote)
           .filter(PortNote.switch_id == sid, PortNote.ifname == ifname).first())
    if remark:
        if row is None:
            row = PortNote(switch_id=sid, ifname=ifname, remark=remark,
                           updated_at=datetime.now())
            db.add(row)
        else:
            row.remark = remark
            row.updated_at = datetime.now()
    elif row is not None:
        db.delete(row)  # 清空备注 = 删除记录
    db.commit()
    return {"ok": True, "ifname": ifname, "remark": remark}
