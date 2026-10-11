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
    """一次 SSH 会话连发 4 条命令:ARP 表 + MAC 地址表 + LLDP 邻居 + 端口状态。
    返回 {arp, macs, lldp, ports, errors};MAC/LLDP/端口单项失败时降级为空列表
    并记入 errors(老设备可能不支持某条命令),ARP 失败则整体抛错。"""
    from netmiko import ConnectHandler

    ensure_ssh_compat()
    vendor = sw.get("vendor", "huawei")
    result = {"arp": [], "macs": [], "lldp": [], "ports": [], "errors": []}
    try:
        conn = ConnectHandler(**_connect_params(sw))
    except Exception as e:
        raise _friendly_ssh_error(e)
    try:
        # 仅执行 display 级只读命令;分页由 netmiko 自动翻页,解析端过滤 More 残留
        def run(cmd: str) -> str:
            out = conn.send_command(cmd, read_timeout=45)
            return (out or "").replace("---- More ----", "")

        result["arp"] = parse_arp_output(run(COMMANDS[vendor]), vendor)
        for key, cmds, parser in (("macs", MAC_COMMANDS, parse_mac_output),
                                  ("lldp", LLDP_COMMANDS, parse_lldp_output),
                                  ("ports", PORT_COMMANDS, parse_ports_output)):
            try:
                result[key] = parser(run(cmds[vendor]))
            except Exception as e:
                result["errors"].append("%s: %s" % (key, str(e)[:120]))
    finally:
        try:
            conn.disconnect()
        except Exception:
            pass
    return result
