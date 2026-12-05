# -*- coding: utf-8 -*-
"""交换机 ARP 采集模块：SSH（netmiko）执行 display arp / show ip arp 并解析。

支持设备：
- huawei 华为        -> display arp all
- h3c     新华三/H3C  -> display arp all
- cisco   思科        -> show ip arp

netmiko 延迟导入：未安装 netmiko 时 Web 界面仍可使用，仅采集功能不可用。
"""
import re
from typing import List, Optional

from .security import decrypt_secret

VENDORS = {
    "huawei": "华为",
    "h3c": "新华三 / H3C",
    "cisco": "思科",
}

DEVICE_TYPES = {
    "huawei": "huawei",
    "h3c": "hp_comware",
    "cisco": "cisco_ios",
}

COMMANDS = {
    "huawei": "display arp all",
    "h3c": "display arp all",
    "cisco": "show ip arp",
}
MAC_COMMANDS = {
    "huawei": "display mac-address",
    "h3c": "display mac-address",
    "cisco": "show mac address-table",
}
LLDP_COMMANDS = {
    "huawei": "display lldp neighbor brief",
    "h3c": "display lldp neighbor list",
    "cisco": "show lldp neighbors",
}
PORT_COMMANDS = {
    "huawei": "display interface brief",
    "h3c": "display interface brief",
    "cisco": "show interface status",
}
# LLDP 详细信息:比简表多出 邻居的管理地址 / Chassis ID / 系统描述 / 能力集 / PVID
LLDP_DETAIL_COMMANDS = {
    "huawei": "display lldp neighbor",
    "h3c": "display lldp neighbor-information verbose",
    "cisco": "show lldp neighbors detail",
}
# Comware V5 与 V7 的个别命令写法不同,按 display version 的版本号区分
H3C_V5_COMMANDS = {
    "lldp": "display lldp neighbor-information list",
    "ports": "display brief interface",
}

_IPV4 = re.compile(r"\b((?:\d{1,3}\.){3}\d{1,3})\b")
# MAC 三种常见格式：xx:xx:xx:xx:xx:xx / xxxx.xxxx.xxxx / xxxx-xxxx-xxxx
_MAC = re.compile(
    r"\b(?:(?:[0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}"
    r"|(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}"
    r"|(?:[0-9A-Fa-f]{4}\-){2}[0-9A-Fa-f]{4})\b"
)
_VLANIF = re.compile(r"Vlan(?:if|-interface)?(\d+)", re.I)
# 华为 display arp 新格式含 "VLAN/LEARNED FROM" 列，如 "30/GE1/0/1"
_VLAN_SLASH = re.compile(r"(?:^|\s)(\d{1,4})\s*/\s*\S")
_IFACE = re.compile(
    r"\b((?:Eth-Trunk|GE|GigabitEthernet|XGE|10GE|25GE|40GE|50GE|100GE|400GE|Eth|Ethernet|"
    r"ME|Vlanif|Vlan-interface|Vlan|Bridge-Aggregation|Route-Aggregation|BAGG|RAGG|"
    r"FastEthernet|Fa|GigabitE|Gi|Ten-GigabitEthernet|TenGigabitEthernet|Te|Port-channel|Po|"
    r"MGE|Mg|M-GigabitEthernet|MGig|InLoopBack|NULL|Tunnel|Trunk|Fc|FGE|HGE|MultiGear)"
    r"[0-9/:.\-]*)",
    re.I,
)


def normalize_mac(raw: str) -> str:
    h = re.sub(r"[:.\-]", "", raw or "").lower()
    return h if len(h) == 12 else ""


def _valid_ip(s: str) -> bool:
    try:
        parts = s.split(".")
        return len(parts) == 4 and all(0 <= int(p) <= 255 for p in parts)
    except Exception:
        return False


def _extract_interface(line: str) -> str:
    m = _IFACE.search(line)
    return m.group(1) if m else ""


def _extract_vlan(line: str, interface: str) -> str:
    m = _VLANIF.search(interface or "") or _VLANIF.search(line)
    if m:
        return m.group(1)
    m = _VLAN_SLASH.search(line)
    if m:
        return m.group(1)
    return ""


def _extract_vlan_h3c(line: str, ip: str) -> str:
    """H3C 格式：ip  mac  vlan  interface  aging  type（vlan 为独立数字列）。"""
    toks = line.split()
    try:
        i = toks.index(ip)
    except ValueError:
        return ""
    if len(toks) > i + 2 and normalize_mac(toks[i + 1]) and toks[i + 2].isdigit():
        return toks[i + 2]
    return ""


def parse_arp_output(text: str, vendor: str = "huawei") -> List[dict]:
    """解析 display arp / show ip arp 文本输出 -> [{ip, mac, vlan, interface}]。"""
    entries = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        ipm = _IPV4.search(line)
        if not ipm or not _valid_ip(ipm.group(1)):
            continue
        if re.match(r"^(IP\s+ADDRESS|Protocol|Internet\s+Address)", line, re.I):
            continue  # 表头
        macm = _MAC.search(line)
        interface = _extract_interface(line)
        vlan = _extract_vlan(line, interface)
        if not vlan:
            vlan = _extract_vlan_h3c(line, ipm.group(1))
        entries.setdefault(ipm.group(1), {
            "ip": ipm.group(1),
            "mac": normalize_mac(macm.group(0)) if macm else "",
            "vlan": vlan,
            "interface": interface,
        })
    return list(entries.values())


_MAC_HEADER = re.compile(
    r"mac[- ]?address|vlan\s*id|Nickname|^Vlan\s+Mac|Type\s+Ports|Total", re.I)


def _mac_is_unicast(mac: str) -> bool:
    """过滤组播/广播/全零 MAC(交换机会学到大量协议组播)。"""
    if not mac or len(mac) != 12:
        return False
    if set(mac) in ({"0"}, {"f"}):
        return False
    return not (int(mac[:2], 16) & 0x01)


def parse_mac_output(text: str) -> List[dict]:
    """解析 display mac-address / show mac address-table -> [{mac, vlan, ifname}]。"""
    rows = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or _MAC_HEADER.search(line):
            continue
        macm = _MAC.search(line)
        if not macm:
            continue
        mac = normalize_mac(macm.group(0))
        if not _mac_is_unicast(mac):
            continue
        ifm = _IFACE.search(line)
        if not ifm:
            continue
        ifname = ifm.group(1)
        if re.match(r"^( vlan)?if|vlanif|bridge|route", ifname, re.I) and \
                not re.search(r"[0-9]/", ifname):
            # 纯三层虚接口(无槽位号)一般不是物理端口,跳过
            pass
        toks = line.replace(macm.group(0), " ").split()
        vlan = ""
        for t in toks:  # 独立数字列即 VLAN
            if t.isdigit() and 1 <= int(t) <= 4094:
                vlan = t
                break
        key = (mac, vlan, ifname)
        rows.setdefault(key, {"mac": mac, "vlan": vlan, "ifname": ifname})
    return list(rows.values())


_LLDP_HEADER = re.compile(
    r"local\s*int|neighbor\s*dev|device\s*id|hold.?time|nbr\s*chassis|"
    r"^local\s+interface|chassis id|^localif", re.I)


def parse_lldp_output(text: str) -> List[dict]:
    """解析 LLDP 邻居输出 -> [{ifname, neighbor_name, neighbor_port}]。

    兼容三种格式:
    - 华为 display lldp neighbor brief:LocalIf  设备名  邻居接口  老化时间
    - H3C display lldp neighbor list:LocalIf  邻居ChassisMAC  邻居端口  系统名(-为未知)
    - 思科 show lldp neighbors:DeviceID  LocalIf  Hold  Cap  PortID
    邻居名优先取系统名/设备名;仅有 Chassis MAC 时以 MAC 作为名字(可借 OUI 认厂商)。
    """
    out = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or _LLDP_HEADER.search(line) or set(line) <= {"-", " ", "*"}:
            continue
        ifaces = _IFACE.findall(line)
        if not ifaces:
            continue
        ifname = ifaces[0]
        neighbor_port = ifaces[1] if len(ifaces) > 1 else ""
        rest = _IFACE.sub(" ", line).split()
        macs = [t for t in rest if normalize_mac(t)]
        names = [t for t in rest
                 if t not in macs and t != "-" and not t.isdigit()
                 and re.search(r"[A-Za-z\u4e00-\u9fff]", t)]
        neighbor_name = names[0] if names else (macs[0] if macs else "")
        if not neighbor_name:
            continue
        key = (ifname, neighbor_name, neighbor_port)
        out.setdefault(key, {"ifname": ifname, "neighbor_name": neighbor_name,
                             "neighbor_port": neighbor_port})
    return list(out.values())


# ---------------------------------------------------------------- LLDP 详细信息
# 接口名缩写规范化:LLDP 简表用缩写(GE1/0/17、XGE1/1/2),详细输出的端口头用全称
# (GigabitEthernet1/0/17、Ten-GigabitEthernet1/1/2),对应时先化成同一种写法
_IF_LONG = (("TENGIGABITETHERNET", "XGE"), ("XGIGABITETHERNET", "XGE"),
            ("MGIGABITETHERNET", "MGE"), ("GIGABITETHERNET", "GE"),
            ("FASTETHERNET", "FE"), ("ETHERNET", "ETH"), ("PORTCHANNEL", "PO"),
            ("BRIDGEAGGREGATION", "BAGG"), ("ROUTEAGGREGATION", "RAGG"),
            ("VLANTERFACE", "VLANIF"))
_IF_SHORT = {"GI": "GE", "FA": "FE", "TE": "XGE"}


def canon_ifname(name: str) -> str:
    s = re.sub(r"[\s\-_]", "", name or "").upper()
    for long, short in _IF_LONG:
        if s.startswith(long):
            s = short + s[len(long):]
            break
    m = re.match(r"^([A-Z]+)(\d.*)$", s)
    if m and m.group(1) in _IF_SHORT:
        s = _IF_SHORT[m.group(1)] + m.group(2)
    return s


# 能力集统一成 Bridge / Router / AP / Phone / Station ... 逗号分隔
_CAP_WORDS = (("wlanaccesspoint", "AP"), ("accesspoint", "AP"), ("wlan", "AP"),
              ("bridge", "Bridge"), ("router", "Router"), ("repeater", "Repeater"),
              ("telephone", "Phone"), ("docsis", "Docsis"), ("station", "Station"),
              ("other", "Other"))
# 思科用字母缩写:O Other / P Repeater / B Bridge / W WLAN AP / R Router / T Telephone / C DOCSIS / S Station
_CAP_LETTERS = {"B": "Bridge", "R": "Router", "T": "Phone", "W": "AP", "C": "Docsis",
                "S": "Station", "M": "Station", "P": "Repeater", "O": "Other"}
# 已规范化过的取值(Bridge、AP …)再过一遍时原样保留,否则 "AP" 不以任何关键字开头会被丢掉
_CAP_DONE = {w.lower(): w for _kw, w in _CAP_WORDS}


def _norm_caps(text: str) -> str:
    words = []
    for tok in re.split(r"[,/;]+|\s+", (text or "").lower()):
        tok = tok.strip(".")
        if not tok:
            continue
        if len(tok) == 1:
            word = _CAP_LETTERS.get(tok.upper())
        else:
            word = _CAP_DONE.get(tok) or \
                next((w for kw, w in _CAP_WORDS if tok.startswith(kw)), None)
        if word and word not in words:
            words.append(word)
    return ",".join(words)


def _med_caps(device_class: str) -> str:
    """没有能力集时退而用 LLDP-MED 设备类别:终端类别 → Station,网络设备 → Bridge。"""
    c = (device_class or "").lower()
    if not c or "unknown" in c:
        return ""
    if "network connectivity" in c:
        return "Bridge"
    return "Station"


def _new_detail(port: str) -> dict:
    return {"ifname": port or "", "chassis": "", "port": "", "name": "", "desc": "",
            "caps": "", "mgmt": "", "pvid": "", "med": ""}


_LLDPA_PORT_H3C = re.compile(
    r"LLDP\s+neighbor-information\s+of\s+port\s*(\d+)?\s*\[\s*([^\]\s]+)\s*\]\s*:?", re.I)
_LLDPA_PORT_HW = re.compile(r"^(\S+)\s+has\s+\d+\s+neighbors?\(s\)?\s*:?$", re.I)
_LLDPA_INDEX = re.compile(r"^(?:LLDP\s+)?neighbor\s*index\s*:", re.I)


def parse_lldp_detail_output(text: str, vendor: str = "h3c") -> List[dict]:
    """解析 LLDP 详细信息 -> [{ifname, chassis, port, name, desc, caps, mgmt, pvid}]。

    ifname 为本端端口(照输出原样,可能是全称),port 为对端端口;
    chassis 为规范化后的 12 位 MAC(非 MAC 形式则原样保留);
    caps 为统一后的能力集;mgmt 只收 IPv4 管理地址,没有则留空。

    华为 / H3C 都是「端口块 + 键值行」:一个本端端口下可以有多个邻居块
    (以 Neighbor index 起头);系统描述的标签行可能留空、内容在后续缩进续行里。
    思科 show lldp neighbors detail 以 Chassis id 起头一块一个邻居。
    """
    if vendor == "cisco":
        return _parse_lldp_detail_cisco(text)
    out, cur_port, last_key = [], "", ""
    cur = None

    def flush():
        nonlocal cur
        if cur and (cur["chassis"] or cur["name"] or cur["port"]):
            out.append(cur)
        cur = None

    for raw in (text or "").splitlines():
        line = raw.rstrip()
        s = line.strip()
        if not s:
            continue
        m = _LLDPA_PORT_H3C.search(s)
        if m:
            flush()
            cur_port, last_key = m.group(2), ""
            continue
        m = _LLDPA_PORT_HW.match(s)
        if m:
            flush()
            cur_port, last_key = m.group(1), ""
            continue
        if _LLDPA_INDEX.match(s):
            flush()
            cur, last_key = _new_detail(cur_port), ""
            continue
        if ":" not in line:
            # 冒号续行:系统描述 / 端口描述的内容
            if cur and last_key == "systemdescription":
                cur["desc"] = (cur["desc"] + " " + s).strip()[:255]
            continue
        key, _, val = line.partition(":")
        k = re.sub(r"[\s_]+", "", key).lower()
        v = val.strip()
        if cur is None:
            if k not in ("chassisid", "systemname", "portid"):
                continue
            cur = _new_detail(cur_port)
        last_key = k
        if k == "chassisid":
            cur["chassis"] = normalize_mac(v) or v
        elif k == "portid":
            cur["port"] = v
        elif k == "systemname":
            cur["name"] = v
        elif k == "systemdescription":
            cur["desc"] = v[:255]
        elif k == "systemcapabilitiesenabled":
            cur["caps"] = _norm_caps(v)
        elif k in ("managementaddress", "managementaddressvalue"):
            cur["mgmt"] = v if _valid_ip(v) else ""
        elif k == "portvlanid(pvid)":
            cur["pvid"] = v if v.isdigit() else ""
        elif k == "deviceclass":
            cur["med"] = v
    flush()
    for d in out:
        if not d["caps"]:
            d["caps"] = _med_caps(d["med"])
        d.pop("med", None)
    return out


# 思科详细输出里除「系统描述」外其余带标签的行:遇到即说明描述块结束
_CISCO_LLDP_LABELS = ("local intf", "local port id", "chassis id", "port id",
                      "port description", "system name", "system description",
                      "time remaining", "system capabilities", "enabled capabilities",
                      "management addresses", "auto negotiation", "physical media",
                      "media attachment", "power", "med ", "med:", "inventory",
                      "capabilities", "device type", "network policies", "location",
                      "vlan id", "peer source mac", "total entries displayed",
                      "ieee 802", "unknown tlv", "tlv ", "oid")


def _parse_lldp_detail_cisco(text: str) -> List[dict]:
    out = []
    cur, in_mgmt, in_desc = None, False, False

    def flush():
        nonlocal cur
        if cur and (cur["chassis"] or cur["name"] or cur["port"]):
            out.append(cur)
        cur = None

    def value(s: str) -> str:
        return s.split(":", 1)[1].strip() if ":" in s else ""

    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s:
            continue
        if set(s) <= {"-"}:
            flush()                     # 邻居之间的分隔线
            continue
        low = s.lower()
        if low.startswith(("local intf", "local port id")):
            # 新版 IOS 在 Chassis id 之前给出本端接口:已经开始的块要先收尾
            if cur is not None and cur["chassis"]:
                flush()
            if cur is None:
                cur = _new_detail("")
            cur["ifname"] = value(s)
            in_desc = False
            continue
        if low.startswith("chassis id"):
            # 前面已由 Local Intf 起了头的块沿用,保住本端接口
            if cur is None or cur["chassis"]:
                flush()
                cur = _new_detail("")
            cur["chassis"] = normalize_mac(value(s)) or value(s)
            in_mgmt = in_desc = False
            continue
        if cur is None:
            continue
        if low.startswith("port id"):
            cur["port"] = value(s)
            in_desc = False
        elif low.startswith("system name"):
            if "not advertised" not in low:
                cur["name"] = value(s)
            in_desc = False
        elif low.startswith("system description"):
            # 描述常在标签行的下一行起,后续无标签行都算描述
            in_desc = "not advertised" not in low
            if in_desc:
                cur["desc"] = value(s)[:255]
        elif low.startswith("enabled capabilities"):
            cur["caps"] = _norm_caps(value(s))
            in_desc = False
        elif low.startswith("system capabilities"):
            cur["med"] = _norm_caps(value(s))   # 暂存"支持的能力",启用项为空时顶替
            in_desc = False
        elif low.startswith("management addresses"):
            in_mgmt = "not advertised" not in low
            in_desc = False
        elif in_mgmt and re.match(r"^ip\s*:", low):
            ip = value(s)
            if _valid_ip(ip) and not cur["mgmt"]:
                cur["mgmt"] = ip
        elif low.startswith(("vlan id", "port vlan id")):
            v = value(s)
            cur["pvid"] = v if v.isdigit() else ""
            in_desc = False
        elif low.startswith("total entries displayed"):
            flush()
        elif in_desc and not low.startswith(_CISCO_LLDP_LABELS):
            cur["desc"] = (cur["desc"] + " " + s).strip()[:255]
        else:
            in_desc = False
    flush()
    for d in out:
        if not d["caps"]:
            d["caps"] = d["med"]
        d.pop("med", None)
    return out


def merge_lldp(brief: List[dict], detail: List[dict], vendor: str = "h3c") -> List[dict]:
    """把 LLDP 详细信息并入简表结果,补充
    neighbor_chassis / neighbor_mgmt / neighbor_caps / neighbor_desc。

    对应规则:先按本端端口(规范化缩写后)在同一端口内找,再要求对端端口一致;
    老版思科的详细输出不带本端接口,退而按 系统名或 chassis + 对端端口 对应。
    拿不到详细信息的邻居保持原样(新字段为空);简表漏掉但详细信息里带本端
    接口的邻居也补进来。结果按「本端端口 + 邻居名」去重(表上有唯一约束)。
    """
    detail = detail or []
    out, seen, used = [], set(), set()
    for b in brief or []:
        item = dict(b)
        ifname = b.get("ifname") or ""
        cidx = [i for i, d in enumerate(detail)
                if d["ifname"] and canon_ifname(d["ifname"]) == canon_ifname(ifname)]
        if not cidx and vendor == "cisco":
            bn = normalize_mac(b.get("neighbor_name") or "")
            cidx = [i for i, d in enumerate(detail) if d["ifname"] == "" and (
                (d["name"] and d["name"].lower() == (b.get("neighbor_name") or "").lower())
                or (bn and d["chassis"] == bn))]
        same_port = [i for i in cidx if i not in used
                     and _port_match(detail[i]["port"], b.get("neighbor_port"))]
        pick = same_port[0] if same_port else next(
            (i for i in cidx if i not in used), None)
        if pick is not None:
            used.add(pick)
            d = detail[pick]
            item.update({
                "neighbor_chassis": d["chassis"], "neighbor_mgmt": d["mgmt"],
                "neighbor_caps": d["caps"], "neighbor_desc": (d["desc"] or "")[:255],
            })
            if not item.get("neighbor_port") and d["port"]:
                item["neighbor_port"] = d["port"]
        else:
            item.setdefault("neighbor_chassis", "")
            item.setdefault("neighbor_mgmt", "")
            item.setdefault("neighbor_caps", "")
            item.setdefault("neighbor_desc", "")
        key = (item.get("ifname") or "", item.get("neighbor_name") or "")
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    for i, d in enumerate(detail):
        if i in used or not d["ifname"]:
            continue
        # 没有系统名的邻居以 Chassis MAC 作名字,写法与简表一致(a0b1-c2d3-e4f5)
        name = d["name"] or _mac_text(d["chassis"])
        key = (d["ifname"], name)
        if not name or key in seen:
            continue
        seen.add(key)
        out.append({"ifname": d["ifname"], "neighbor_name": name,
                    "neighbor_port": d["port"], "neighbor_chassis": d["chassis"],
                    "neighbor_mgmt": d["mgmt"], "neighbor_caps": d["caps"],
                    "neighbor_desc": (d["desc"] or "")[:255]})
    return out


def _port_match(a: str, b: str) -> bool:
    """两端端口名是否指同一个口(有一方未知时视为匹配)。"""
    if not a or not b:
        return True
    return a == b or canon_ifname(a) == canon_ifname(b)


def _mac_text(mac12: str) -> str:
    """12 位 MAC → a0b1-c2d3-e4f5(与华为 / H3C 回显写法一致);非 MAC 原样返回。"""
    m = normalize_mac(mac12 or "")
    return "-".join(m[i:i + 4] for i in range(0, 12, 4)) if m else (mac12 or "")


def _is_comware_v5(version_output: str) -> bool:
    """display version 的版本号小于 7(Comware V5 及更早)→ 用旧命令写法。

    V7 首行 "H3C Comware Software, Version 7.1.070, Release ...";
    V5 首行 "H3C Comware Software, Version 5.20, Release ...",更老的机型版本号
    不一定在首行,所以取全文第一个 Version 号。"""
    m = re.search(r"Version\s*:?\s*(\d+)\.", version_output or "", re.I)
    return bool(m and int(m.group(1)) < 7)


_PORT_HEADER = re.compile(r"interface:|^phy:|inrate|speed\s+duplex|port\s+name|"
                          r"^interface\s+link|^\*:\s*down", re.I)


def parse_ports_output(text: str) -> List[dict]:
    """解析 display interface brief / show interface status -> [{ifname, link, pvid}]。
    link 为 'up' / 'down'(管理与物理均含)。
    华为/H3C brief 分两段:route mode(三层口)与 physical mode(物理口);
    三层虚接口(Vlan/Vlanif/InLoop/NULL/REG/Tunnel)排除,保留物理口与聚合口。
    """
    out = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or _PORT_HEADER.search(line) or set(line) <= {"-", " ", "*"}:
            continue
        m = _IFACE.match(line) or _IFACE.search(line.split()[0] if line.split() else "")
        if not m:
            # 华为 brief 接口列可能带 '*'/'#' 前缀(*:down #:admin down)
            m2 = re.match(r"^[*#]?\s*(\S+)$", line)
            m = _IFACE.match(m2.group(1)) if m2 else None
        if not m:
            continue
        ifname = m.group(1)
        if re.match(r"(?i)^(vlan|inloop|null|reg|tunnel|mtunnel|cel|ser)", ifname):
            continue  # 排除三层虚接口,保留物理口与聚合口(RAGG/BAGG/Eth-Trunk)
        link = "up" if re.search(r"(?:^|\s)(up|connected)(?:\s|$|\()", line, re.I) \
            else "down"
        pvid = ""
        for t in line[len(ifname):].split():
            if t.isdigit() and 1 <= int(t) <= 4094:
                pvid = t
                break
        out[ifname] = {"ifname": ifname, "link": link, "pvid": pvid}
    return list(out.values())


def _connect_params(sw: dict) -> dict:
    password = sw.get("password_plain") or decrypt_secret(sw.get("password_enc"))
    vendor = sw.get("vendor", "huawei")
    return {
        "device_type": DEVICE_TYPES[vendor],
        "host": sw["ip"],
        "port": int(sw.get("port") or 22),
        "username": sw.get("username", ""),
        "password": password,
        "timeout": 22,
        "banner_timeout": 18,
        "auth_timeout": 20,
        "conn_timeout": 22,
    }


_SSH_COMPAT_CHECKED = False


def ensure_ssh_compat() -> None:
    """校验 paramiko 具备老款交换机所需的 SSH 算法。

    华为 / H3C / 思科老设备通常只提供 ssh-rsa(SHA-1)主机密钥与 SHA-1 系列
    密钥交换算法;paramiko 4.0+ 已整体移除这些算法,握手时会报
    "Incompatible ssh peer (no acceptable host key)"。
    本项目因此锁定 paramiko 3.x(requirements.txt),这里在使用前校验,
    若运行环境误装了新版本,给出明确的修复指引而不是晦涩的握手报错。
    """
    global _SSH_COMPAT_CHECKED
    if _SSH_COMPAT_CHECKED:
        return
    from paramiko.transport import Transport

    if "ssh-rsa" not in getattr(Transport, "_key_info", {}):
        raise RuntimeError(
            "当前安装的 paramiko 已移除 ssh-rsa 主机密钥支持,无法连接仅提供"
            "该算法的老款交换机;请执行 pip install \"paramiko>=3.4,<4\" "
            "并重启服务后重试")
    _SSH_COMPAT_CHECKED = True


def _friendly_ssh_error(e: Exception) -> Exception:
    """把 SSH 握手算法不兼容类报错翻译为可操作的提示,其余原样返回。"""
    low = str(e).lower()
    if "no acceptable host key" in low or "no acceptable kex" in low:
        return RuntimeError(
            "交换机 SSH 算法过旧,客户端无法与其协商(设备仅提供 ssh-rsa/DSA "
            "主机密钥或 SHA-1 密钥交换)。可依次尝试:"
            "① 在交换机上重新生成 RSA 密钥并启用 SSHv2"
            "(华为/H3C: public-key local create rsa;"
            "思科: crypto key generate rsa modulus 1024);"
            "② 升级交换机固件;"
            "③ 检查服务端 paramiko 版本(requirements.txt 已锁定 3.x)。"
            "原始错误: " + str(e))
    return e


def test_ssh(vendor: str, ip: str, port: int, username: str, password: str) -> str:
    """测试 SSH 登录，成功返回设备回显的版本摘要片段。"""
    from netmiko import ConnectHandler

    ensure_ssh_compat()
    params = _connect_params({
        "vendor": vendor, "ip": ip, "port": port,
        "username": username, "password_plain": password,
    })
    try:
        conn = ConnectHandler(**params)
    except Exception as e:
        raise _friendly_ssh_error(e)
    try:
        cmd_ver = {"huawei": "display version", "h3c": "display version",
                   "cisco": "show version"}.get(vendor, "display version")
        out = conn.send_command(cmd_ver, read_timeout=30)
        head = (out or "").strip().splitlines()
        return head[0] if head else "连接成功"
    finally:
        try:
            conn.disconnect()
        except Exception:
            pass


def collect_arp(sw: dict) -> List[dict]:
    """SSH 登录交换机并采集 ARP 表。sw 需包含
    vendor/ip/port/username/password_enc(或 password_plain)。"""
    from netmiko import ConnectHandler

    ensure_ssh_compat()
    vendor = sw.get("vendor", "huawei")
    try:
        conn = ConnectHandler(**_connect_params(sw))
    except Exception as e:
        raise _friendly_ssh_error(e)
    try:
        # 仅执行 display 级只读命令;分页由 netmiko 自动翻页,解析端过滤 More 残留
        output = conn.send_command(COMMANDS[vendor], read_timeout=60)
    finally:
        try:
            conn.disconnect()
        except Exception:
            pass
    output = (output or "").replace("---- More ----", "")
    return parse_arp_output(output, vendor)


def collect_details(sw: dict) -> dict:
    """一次 SSH 会话连发多条只读命令:ARP 表 + MAC 地址表 + LLDP 邻居(简表 + 详细)
    + 端口状态;H3C 另先执行 display version 以区分 Comware V5 / V7 的命令写法。
    返回 {arp, macs, lldp, lldp_detail, ports, errors};lldp 已并入详细信息的
    管理地址 / Chassis / 能力集。MAC/LLDP/端口单项失败时降级为空列表并记入
    errors(老设备可能不支持某条命令),ARP 失败则整体抛错。"""
    from netmiko import ConnectHandler

    ensure_ssh_compat()
    vendor = sw.get("vendor", "huawei")
    result = {"arp": [], "macs": [], "lldp": [], "lldp_detail": [], "ports": [],
              "errors": []}
    try:
        conn = ConnectHandler(**_connect_params(sw))
    except Exception as e:
        raise _friendly_ssh_error(e)
    try:
        # 仅执行 display 级只读命令;分页由 netmiko 驱动在登录后自动关闭
        def run(cmd: str) -> str:
            out = conn.send_command(cmd, read_timeout=45)
            return (out or "").replace("---- More ----", "")

        result["arp"] = parse_arp_output(run(COMMANDS[vendor]), vendor)
        lldp_cmd, port_cmd = LLDP_COMMANDS[vendor], PORT_COMMANDS[vendor]
        if vendor == "h3c":
            try:
                if _is_comware_v5(run("display version")):
                    lldp_cmd = H3C_V5_COMMANDS["lldp"]
                    port_cmd = H3C_V5_COMMANDS["ports"]
            except Exception as e:
                result["errors"].append("version: %s" % str(e)[:120])
        for key, cmd, parser in (("macs", MAC_COMMANDS[vendor], parse_mac_output),
                                 ("lldp", lldp_cmd, parse_lldp_output),
                                 ("lldp_detail", LLDP_DETAIL_COMMANDS[vendor],
                                  parse_lldp_detail_output),
                                 ("ports", port_cmd, parse_ports_output)):
            try:
                result[key] = parser(run(cmd), vendor) if key == "lldp_detail" \
                    else parser(run(cmd))
            except Exception as e:
                result["errors"].append("%s: %s" % (key, str(e)[:120]))
        try:
            result["lldp"] = merge_lldp(result["lldp"], result["lldp_detail"], vendor)
        except Exception as e:
            result["errors"].append("lldp_merge: %s" % str(e)[:120])
    finally:
        try:
            conn.disconnect()
        except Exception:
            pass
    return result
