# -*- coding: utf-8 -*-
"""采集解析器单元测试:python test_parser.py"""
from app.collector import (normalize_mac, parse_arp_output, parse_lldp_output,
                           parse_mac_output, parse_ports_output)

HUAWEI_V200 = """
 IP ADDRESS      MAC ADDRESS    EXPIRE(M) TYPE INTERFACE   VPN-INSTANCE
                                                          VLAN/LEARNED FROM
------------------------------------------------------------------------------
 192.168.30.1    5489-98b6-3f1a            I -  Vlanif30                   --
 192.168.30.10   5489-9812-2211  12        D-0  GE1/0/1     --            30/--
 192.168.30.11   5489-9812-2222  18        D-0  GE1/0/2     --            30/--
------------------------------------------------------------------------------
 Total:118       Dynamic:112     Static:6    Interface:0

"""

CISCO = """
Protocol  Address          Age (min)  Hardware Addr   Type   Interface
Internet  10.1.1.1                5   aaaa.bbbb.cccc  ARPA   Vlan10
Internet  10.1.1.20               2   1111.2222.3333  ARPA   GigabitEthernet0/1
Internet  10.1.1.254              0   aaaa.bbbb.ccdd  ARPA   Vlan10
"""

H3C = """
  IP address      MAC address    VLAN  Interface   Aging Type
  192.168.1.2     5489-98c1-1234  100   BAGG1       19    D
  192.168.1.3     5489-98c1-5678  100   GE1/0/1     18    D
  192.168.1.1     5489-98c1-1000        Vlan-interface100  20  S
"""

HUAWEI_MAC_TABLE = """
MAC address table of slot 0:
-------------------------------------------------------------------------------
MAC Address    VLAN    Type       PEVLAN CEVLAN Port                Multi-port
-------------------------------------------------------------------------------
5489-98b6-3f1a 10      dynamic    0      -      GE1/0/1             N/A
5489-aa00-2871 20      dynamic    0      -      GE1/0/24            N/A
0018-82de-ad10 30      dynamic    0      -      Eth-Trunk1          N/A
0100-5e00-0005 40      dynamic    0      -      GE1/0/2             N/A
-------------------------------------------------------------------------------
Total matching items on slot 0 listed = 4
"""

CISCO_MAC_TABLE = """
          Mac Address Table
-------------------------------------------
Vlan    Mac Address       Type        Ports
----    -----------       --------    -----
  10    5489.98b6.3f1a    DYNAMIC     Gi0/1
  20    5489.98b6.3f1b    DYNAMIC     Gi0/24
"""

HUAWEI_LLDP = """
Local Intf    Neighbor Dev             Neighbor Intf          Exptime(m)
GE1/0/24      SW-Core-01               GE1/0/1                98
GE1/0/23      5489-aa00-2871           GE2/0/1                87
"""

CISCO_LLDP = """
Device ID           Local Intf     Hold-time  Capability  Port ID
SW-Core-01          Gi0/24         120        B,R         Gi0/1
"""

# 楼层交换机(H3C)display lldp neighbor list 真实输出(节选):
# 邻居以 Chassis MAC 标识,系统名 '-' 表示未知
H3C_LLDP_LIST = """
Chassis ID : * -- -- Nearest nontpmr bridge neighbor
             # -- -- Nearest customer bridge neighbor
             Default -- -- Nearest bridge neighbor
LocalIf         Nbr chassis ID  Nbr port ID                     Nbr system name
GE1/0/1         1c83-4197-152e  1c83-4197-152e                  -
GE1/0/17        c0b8-e6fa-6031  Gi0/20                          Ruijie
GE1/0/20        c0b8-e6fa-61a2  Gi0/20                          Ruijie
XGE1/1/2        905d-7c76-e924  Ten-GigabitEthernet1/0/52       ZhuanWang-JieRu-1F-Bei
"""

HUAWEI_PORT_BRIEF = """
PHY: Physical   *: down  #: administratively down
Interface               Speed    Duplex   Link  PVID  Description
GE1/0/1                 1000(a)  full(a)  up    10    office-pc
GE1/0/2                 1000(a)  full(a)  down  20
Eth-Trunk1              10G(a)   full(a)  up    30    uplink
Vlanif10                --       --       up    --
"""

CISCO_PORT_STATUS = """
Port      Name               Status        Vlan    Duplex  Speed Type
Gi0/1     office-pc          connected     10      a-full a-1000 10/100/1000BaseTX
Gi0/2                        notconnect    20      auto   auto 10/100/1000BaseTX
"""

# 楼层交换机(H3C Comware V7)display interface brief 真实输出(节选):
# 两段式,route mode 为三层口(虚接口需排除),physical mode 为物理口
H3C_PORT_BRIEF = """
Brief information on interfaces in route mode:
Link: ADM - administratively down; Stby - standby
Protocol: (s) - spoofing
Interface            Link Protocol Primary IP      Description
InLoop0              UP   UP(s)    --
MGE0/0/0             DOWN DOWN     --
NULL0                UP   UP(s)    --
REG0                 UP   --       --
RAGG1                UP   UP       192.168.255.2   UP_To_IPS
XGE1/0/27            UP   UP       --
Vlan30               UP   UP       192.168.30.254  shipinhuiyi
Vlan40               UP   UP       192.168.40.254
Brief information on interfaces in physical mode:
Link: ADM - administratively down; Stby - standby
Speed/Duplex: auto negotiate, /?/ indicate negotiation result
Interface            Speed   Duplex   Link  PVID  Description
XGE1/0/1             10G(a)  full(a)  up    30    ap-3f
GE1/0/1             1000(a) full(a)  up    30    pc-101
GE1/0/2             --      --       down  30
"""

def run():
    hw = parse_arp_output(HUAWEI_V200, "huawei")
    assert len(hw) == 3, hw
    by_ip = {e["ip"]: e for e in hw}
    assert by_ip["192.168.30.1"]["mac"] == "548998b63f1a"
    assert by_ip["192.168.30.1"]["vlan"] == "30"
    assert by_ip["192.168.30.1"]["interface"].lower().startswith("vlanif")
    assert by_ip["192.168.30.10"]["vlan"] == "30", by_ip["192.168.30.10"]
    assert by_ip["192.168.30.10"]["interface"] == "GE1/0/1"
    assert by_ip["192.168.30.10"]["mac"] == "548998122211"

    cs = parse_arp_output(CISCO, "cisco")
    by_ip = {e["ip"]: e for e in cs}
    assert len(cs) == 3, cs
    assert by_ip["10.1.1.1"]["mac"] == "aaaabbbbcccc"
    assert by_ip["10.1.1.1"]["vlan"] == "10"
    assert by_ip["10.1.1.20"]["interface"].startswith("GigabitEthernet")

    h3 = parse_arp_output(H3C, "h3c")
    by_ip = {e["ip"]: e for e in h3}
    assert len(h3) == 3, h3
    assert by_ip["192.168.1.2"]["mac"] == "548998c11234"
    assert by_ip["192.168.1.2"]["vlan"] == "100"
    assert by_ip["192.168.1.2"]["interface"] == "BAGG1"
    # H3C 自身 SVI 表项:接口 Vlan-interface100,VLAN 从接口名推断
    assert by_ip["192.168.1.1"]["interface"] == "Vlan-interface100", by_ip["192.168.1.1"]
    assert by_ip["192.168.1.1"]["vlan"] == "100", by_ip["192.168.1.1"]

    assert normalize_mac("54:89:98:B6:3F:1A") == "548998b63f1a"
    assert normalize_mac("aaaa.bbbb.cccc") == "aaaabbbbcccc"

    # —— MAC 地址表解析(华为/思科),组播与表头过滤 ——
    macs = parse_mac_output(HUAWEI_MAC_TABLE)
    by_ifname = {m["ifname"]: m for m in macs}
    assert by_ifname["GE1/0/1"] == {"mac": "548998b63f1a", "vlan": "10", "ifname": "GE1/0/1"}
    assert by_ifname["Eth-Trunk1"]["mac"] == "001882dead10"
    assert all(m["mac"] != "01005e000005" for m in macs), "组播未过滤"
    assert len(macs) == 3, macs
    cs_macs = parse_mac_output(CISCO_MAC_TABLE)
    assert cs_macs[0] == {"mac": "548998b63f1a", "vlan": "10", "ifname": "Gi0/1"}, cs_macs

    # —— LLDP 邻居解析(华为 brief / 思科) ——
    lldp = parse_lldp_output(HUAWEI_LLDP)
    assert lldp[0] == {"ifname": "GE1/0/24", "neighbor_name": "SW-Core-01",
                       "neighbor_port": "GE1/0/1"}, lldp
    assert lldp[1]["ifname"] == "GE1/0/23" and lldp[1]["neighbor_name"] == "5489-aa00-2871"
    cs_lldp = parse_lldp_output(CISCO_LLDP)
    assert cs_lldp[0] == {"ifname": "Gi0/24", "neighbor_name": "SW-Core-01",
                          "neighbor_port": "Gi0/1"}, cs_lldp

    # —— H3C neighbor list(真机格式):Chassis MAC / 系统名 '-' ——
    h3_lldp = parse_lldp_output(H3C_LLDP_LIST)
    by = {(l["ifname"], l["neighbor_name"]): l for l in h3_lldp}
    assert ("GE1/0/1", "1c83-4197-152e") in by, h3_lldp  # 无系统名 → chassis MAC 作名字
    assert by[("GE1/0/17", "Ruijie")]["neighbor_port"] == "Gi0/20"
    assert by[("XGE1/1/2", "ZhuanWang-JieRu-1F-Bei")]["neighbor_port"] == \
        "Ten-GigabitEthernet1/0/52"
    assert len(h3_lldp) == 4, h3_lldp

    # —— 端口状态解析(华为 brief / 思科 status),VLANIF 排除 ——
    ports = parse_ports_output(HUAWEI_PORT_BRIEF)
    by_name = {p["ifname"]: p for p in ports}
    assert by_name["GE1/0/1"] == {"ifname": "GE1/0/1", "link": "up", "pvid": "10"}, ports
    assert by_name["GE1/0/2"]["link"] == "down"
    assert by_name["Eth-Trunk1"]["link"] == "up"
    assert all("Vlanif" not in p["ifname"] for p in ports), "VLANIF 未排除"
    cs_ports = parse_ports_output(CISCO_PORT_STATUS)
    by_name = {p["ifname"]: p for p in cs_ports}
    assert by_name["Gi0/1"]["link"] == "up" and by_name["Gi0/1"]["pvid"] == "10"
    assert by_name["Gi0/2"]["link"] == "down"

    # —— H3C 两段式 brief(真机格式):虚接口排除、物理口/聚合口保留 ——
    h3_ports = parse_ports_output(H3C_PORT_BRIEF)
    by_name = {p["ifname"]: p for p in h3_ports}
    for vi in ("Vlan30", "Vlan40", "InLoop0", "NULL0", "REG0"):
        assert vi not in by_name, "虚接口 %s 未排除" % vi
    assert by_name["RAGG1"]["link"] == "up" and by_name["RAGG1"]["pvid"] == ""
    assert by_name["XGE1/0/27"]["link"] == "up"
    assert by_name["GE1/0/1"] == {"ifname": "GE1/0/1", "link": "up", "pvid": "30"}
    assert by_name["GE1/0/2"]["link"] == "down"
    assert by_name["MGE0/0/0"]["link"] == "down"

    print("PARSER TESTS PASSED")


if __name__ == "__main__":
    run()
