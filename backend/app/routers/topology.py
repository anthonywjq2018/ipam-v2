# -*- coding: utf-8 -*-
"""网络拓扑:根据 LLDP 邻居还原「已纳管交换机 / 未纳管邻居」及其连线,
并把 ARP 表、MAC 地址表关联到邻居上——邻居自己的管理 IP 从哪来、
它后面挂着哪些终端。只读计算,不落库。"""
import ipaddress
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..collector import VENDORS, _norm_caps, canon_ifname, normalize_mac
from ..db import get_db
from ..deps import require_db, require_user
from ..models import ArpEntry, LldpNeighbor, MacRow, Switch, SwitchPort
from ..oui import vendor_code_from_desc, vendor_code_from_mac, vendor_of

router = APIRouter(prefix="/api/topology", tags=["topology"])

MAX_HOSTS = 50      # 每个邻居最多带出的终端明细条数(总数另计)
_MGMT_NEAR = 16     # 推断管理 IP 时允许的 MAC 偏移:SVI 的 MAC 常为 chassis MAC + 小偏移


def _fmt(t):
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else None


def _is_ipv4(s: str) -> bool:
    try:
        return ipaddress.ip_address(s or "").version == 4
    except ValueError:
        return False


def _is_mac_name(name: str) -> bool:
    """邻居没有系统名时,名字就是它的 Chassis MAC。"""
    return bool(normalize_mac(name or ""))


def _width(s: str) -> int:
    """显示宽度:汉字算 2。"""
    return sum(2 if ord(ch) > 255 else 1 for ch in (s or ""))


def _looks_like_iface(port: str) -> bool:
    """对端端口是不是接口名(交换机 / 路由器的习惯);终端设备的对端端口往往是它自己的 MAC。"""
    p = (port or "").strip()
    return bool(p) and not normalize_mac(p) and any(ch.isdigit() for ch in p) \
        and any(ch.isalpha() for ch in p)


def classify(caps: str, neighbor_port: str, port_mac_count: int) -> tuple:
    """判断邻居的设备类型,返回 (kind, source)。

    kind: switch(含路由器)/ ap / endpoint(摄像头、话机、打印机等)/ unknown
    source: caps = LLDP 能力集或 LLDP-MED 设备类别;portid = 按对端端口形态推断;
            macs = 按端口下 MAC 数量推测;空 = 无法判断
    """
    words = {w for w in _norm_caps(caps or "").split(",") if w}
    if words:
        if "AP" in words:                 # AP 通常同时声明 Bridge,以 AP 为准
            return "ap", "caps"
        if "Bridge" in words or "Router" in words:
            return "switch", "caps"
        if "Station" in words or "Phone" in words:
            return "endpoint", "caps"
        return "unknown", "caps"
    if _looks_like_iface(neighbor_port):
        return "switch", "portid"
    if _is_mac_name(neighbor_port):
        return "endpoint", "portid"
    # 对端端口也未知:按该端口下学到的 MAC 数量推测(终端通常只有一个 MAC)
    return ("switch", "macs") if port_mac_count >= 2 else ("unknown", "")


def _ips_for(arp: dict, mac: str) -> list:
    """一个 MAC 对应的 IP(在线条目优先、去重)。"""
    pairs = arp.get(mac) or ()
    ips = []
    for ip, _online in sorted(pairs, key=lambda p: (not p[1], p[0])):
        if ip not in ips:
            ips.append(ip)
    return ips


def _associate(row, port_macs: set, arp: dict):
    """把一条 LLDP 邻居记录与 ARP / MAC 表关联。

    返回 (mgmt, mgmt_source, near_macs):mgmt_source 为
    lldp(LLDP 管理地址) / arp(chassis MAC 在 ARP 表里) / inferred(同前缀、
    偏移很小且就学在该端口上的 MAC) / 空(没找到)。
    """
    chassis = normalize_mac(row.neighbor_chassis or "")
    near = {chassis} if chassis else set()
    if chassis:
        base = int(chassis, 16)
        near |= {m for m in port_macs
                 if m[:6] == chassis[:6] and abs(int(m, 16) - base) <= _MGMT_NEAR}
    if _is_ipv4(row.neighbor_mgmt or ""):
        return row.neighbor_mgmt, "lldp", near
    if chassis:
        ips = _ips_for(arp, chassis)
        if ips:
            return ips[0], "arp", near
    for m in sorted(near - {chassis}):
        ips = _ips_for(arp, m)
        if ips:
            return ips[0], "inferred", near
    return "", "", near


@router.get("")
def topology(db: Session = Depends(get_db), _=Depends(require_db),
             me=Depends(require_user)):
    switches = db.query(Switch).order_by(Switch.id).all()
    sw_by_name = {s.name.strip().lower(): s for s in switches}
    sw_by_ip = {s.ip.strip(): s for s in switches}

    # MAC → {(ip, online)};(交换机, 本端端口) → {mac}
    arp = {}
    for ip, mac, online in db.query(ArpEntry.ip, ArpEntry.mac, ArpEntry.online):
        m = normalize_mac(mac or "")
        if m:
            arp.setdefault(m, set()).add((ip, bool(online)))
    macs_by_port, mac_count = {}, {}
    for sw_id, ifname, mac in db.query(MacRow.switch_id, MacRow.ifname, MacRow.mac):
        m = normalize_mac(mac or "")
        if not m:
            continue
        macs_by_port.setdefault((sw_id, ifname), set()).add(m)
        mac_count[sw_id] = mac_count.get(sw_id, 0) + 1
    port_total, port_up = {}, {}
    for sw_id, link in db.query(SwitchPort.switch_id, SwitchPort.link):
        port_total[sw_id] = port_total.get(sw_id, 0) + 1
        if link == "up":
            port_up[sw_id] = port_up.get(sw_id, 0) + 1

    unmanaged, edges, by_pair = {}, {}, {}
    seen_host_macs = {}

    def node_key_of(row, mgmt):
        """邻居归属:名字或管理地址命中已纳管交换机 → 归为该交换机;否则按 chassis 识别。"""
        sw = sw_by_name.get((row.neighbor_name or "").strip().lower())
        if sw is None and mgmt:
            sw = sw_by_ip.get(mgmt)
        if sw is not None:
            return "m:%d" % sw.id, sw
        chassis = normalize_mac(row.neighbor_chassis or "")
        if chassis:
            return "u:mac:" + chassis, None
        return "u:name:" + (row.neighbor_name or "").strip().lower(), None

    lldp_total = {}
    rows = (db.query(LldpNeighbor, Switch).join(Switch, LldpNeighbor.switch_id == Switch.id)
            .order_by(LldpNeighbor.switch_id, LldpNeighbor.ifname).all())
    for row, sw in rows:
        lldp_total[sw.id] = lldp_total.get(sw.id, 0) + 1
        port_macs = macs_by_port.get((sw.id, row.ifname), set())
        mgmt, source, near = _associate(row, port_macs, arp)
        key, matched = node_key_of(row, mgmt)
        node = None
        if matched is None:
            chassis = normalize_mac(row.neighbor_chassis or "")
            kind, kind_src = classify(row.neighbor_caps or "", row.neighbor_port or "",
                                      len(port_macs))
            vendor = vendor_code_from_desc(row.neighbor_desc or "") or \
                (vendor_code_from_mac(chassis) if chassis else None)
            oui_label = vendor_of(chassis) if chassis else None
            node = unmanaged.setdefault(key, {
                "key": key, "name": row.neighbor_name, "chassis": chassis,
                "mgmt": "", "mgmt_source": "", "vendor": vendor,
                "vendor_label": VENDORS.get(vendor) or oui_label or "",
                "vendor_supported": vendor in VENDORS, "kind": kind,
                "kind_source": kind_src, "desc": row.neighbor_desc or "",
                "seen_by": [], "host_count": 0, "hosts": [],
            })
            # 多条记录指向同一邻居(多台上联口、或被多台交换机同时看到)时补全信息
            if not node["mgmt"] and mgmt:
                node["mgmt"], node["mgmt_source"] = mgmt, source
                own = [h for h in node["hosts"] if h["ip"] == mgmt]   # 它自己不算终端
                node["hosts"] = [h for h in node["hosts"] if h["ip"] != mgmt]
                node["host_count"] -= len(own)
            if not node["desc"] and row.neighbor_desc:
                node["desc"] = row.neighbor_desc
            if node["kind"] == "unknown" and kind != "unknown":
                node["kind"], node["kind_source"] = kind, kind_src
            if not node["vendor"]:
                node["vendor"] = vendor
                node["vendor_supported"] = vendor in VENDORS
                node["vendor_label"] = VENDORS.get(vendor) or oui_label or ""
            node["seen_by"].append({"switch_id": sw.id, "switch_name": sw.name,
                                    "ifname": row.ifname,
                                    "neighbor_port": row.neighbor_port or ""})

            # 下挂终端:从本端这个口学到的 MAC(去掉邻居自己的)去 ARP 表里换 IP。
            # 同一台邻居被多台交换机 / 多个上联口看到时,同一个 MAC 只算一台
            if node["kind"] != "endpoint":
                for m in sorted(port_macs - near):
                    if m in seen_host_macs.setdefault(key, set()):
                        continue
                    ips = _ips_for(arp, m)
                    if not ips or node["mgmt"] in ips:
                        continue
                    seen_host_macs[key].add(m)
                    node["host_count"] += 1
                    if len(node["hosts"]) < MAX_HOSTS:
                        node["hosts"].append({"ip": ips[0], "mac": m,
                                              "vendor": vendor_of(m) or ""})

        # 连线:两台设备互相看到时合并为一条,并带上两端端口
        a, pa, b, pb = "m:%d" % sw.id, row.ifname, key, row.neighbor_port or ""
        if a == b:
            continue          # 邻居被认成本机自己(端口自环时才会出现)
        pair = by_pair.setdefault(frozenset((a, b)), [])
        same = None
        for need_port_match in (True, False):
            # 先找端口对得上的;找不到再找「本侧端口还空着」的——那条是对端先报出来
            # 的同一根线(两台设备间有多条链路、两端上报顺序不一致时也能对上)
            for e in pair:
                mine = "pa" if e["a"] == a else "pb"
                if (canon_ifname(e[mine]) == canon_ifname(pa)) if need_port_match \
                        else (not e[mine]):
                    same = e
                    break
            if same is not None:
                break
        if same is not None:
            from_a = same["a"] == a
            mine, peer = ("pa", "pb") if from_a else ("pb", "pa")
            same[mine] = same[mine] or pa      # 本端自己的端口以本端上报为准
            same[peer] = same[peer] or pb      # 对端端口缺了就用对端报的补上
            same["both_ways"] = same["both_ways"] or not from_a
        else:
            eid = "e%d" % (len(edges) + 1)
            e = {"id": eid, "a": a, "pa": pa, "b": b, "pb": pb, "both_ways": False}
            edges[eid] = e
            pair.append(e)

    # 名字相同的未纳管设备(如多台没改出厂系统名的交换机)用 chassis 后 4 位区分;
    # 没有系统名的终端(名字就是 MAC)显示成「厂商 终端 xxxx」——厂商名太长(OUI 库里
    # 多是公司全称)就只留「终端 xxxx」,厂商在卡片第二行、表格厂商列里都有
    name_count = {}
    for n in unmanaged.values():
        name_count[n["name"]] = name_count.get(n["name"], 0) + 1
    for n in unmanaged.values():
        if _is_mac_name(n["name"]):
            tail = n["chassis"][-4:] if n["chassis"] else ""
            label = n["vendor_label"] if _width(n["vendor_label"]) <= 12 else ""
            n["display_name"] = "{}终端 {}".format((label + " ") if label else "", tail)
        elif name_count[n["name"]] > 1 and n["chassis"]:
            n["display_name"] = "%s (%s)" % (n["name"], n["chassis"][-4:])
        else:
            n["display_name"] = n["name"]

    managed = [{
        "id": s.id, "name": s.name, "ip": s.ip, "vendor": s.vendor,
        "vendor_label": VENDORS.get(s.vendor, s.vendor), "enabled": bool(s.enabled),
        "last_ok": s.last_ok, "last_collect_at": _fmt(s.last_collect_at),
        "ports_total": port_total.get(s.id, 0), "ports_up": port_up.get(s.id, 0),
        "mac_count": mac_count.get(s.id, 0), "lldp_count": lldp_total.get(s.id, 0),
    } for s in switches]

    def _ref(key):
        if key.startswith("m:"):
            return {"type": "managed", "id": int(key[2:])}
        return {"type": "unmanaged", "key": key}

    return {
        "generated_at": _fmt(datetime.now()),
        "managed": managed,
        "unmanaged": list(unmanaged.values()),
        "edges": [{"id": e["id"], "src": _ref(e["a"]), "src_port": e["pa"],
                   "dst": _ref(e["b"]), "dst_port": e["pb"],
                   "both_ways": e["both_ways"]} for e in edges.values()],
        "counts": {
            "managed": len(managed),
            "unmanaged": len(unmanaged),
            "unmanaged_switches": sum(1 for n in unmanaged.values() if n["kind"] == "switch"),
            "edges": len(edges),
            "hosts": sum(n["host_count"] for n in unmanaged.values()),
        },
    }
