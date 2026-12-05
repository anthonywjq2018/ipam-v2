# -*- coding: utf-8 -*-
"""采集解析器单元测试:python test_parser.py"""
from app.collector import (canon_ifname, merge_lldp, normalize_mac,
                           parse_arp_output, parse_lldp_detail_output,
                           parse_lldp_output, parse_mac_output,
                           parse_ports_output)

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

# H3C display lldp neighbor list(格式取自 Comware V7 真机,设备名 / MAC 均为虚构值):
# 邻居以 Chassis MAC 标识,系统名 '-' 表示未知;两台锐捷接入交换机用同一个出厂默认系统名
H3C_LLDP_LIST = """
Chassis ID : * -- -- Nearest nontpmr bridge neighbor
             # -- -- Nearest customer bridge neighbor
             Default -- -- Nearest bridge neighbor
LocalIf         Nbr chassis ID  Nbr port ID                     Nbr system name
GE1/0/1         a0b1-c2d3-e4f5  a0b1-c2d3-e4f5                  -
GE1/0/17        d8c4-6a1b-0001  Gi0/20                          Ruijie
GE1/0/20        d8c4-6a1b-0002  Gi0/20                          Ruijie
XGE1/1/2        58a6-2b7c-9a01  Ten-GigabitEthernet1/0/52       Private-Net-Acc-1F
"""

# H3C display lldp neighbor-information verbose(格式取自 Comware V7 真机,值为虚构):
# 同一本端端口下可以有多个邻居块(LLDP neighbor index 起头);终端类设备只报 chassis/port ID,
# 系统描述是标签行留空、后续以缩进续行
H3C_LLDP_VERBOSE = """
LLDP neighbor-information of port 1[GigabitEthernet1/0/1]:
LLDP agent nearest-bridge:
 LLDP neighbor index : 1607
 Update time         : 351 days, 21 hours, 6 minutes, 24 seconds
 Chassis type        : MAC address
 Chassis ID          : a0b1-c2d3-e4f5
 Port ID type        : MAC address
 Port ID             : a0b1-c2d3-e4f5
 Time to live        : 3601
 Auto-negotiation supported : Yes
 OperMau                    : Speed(0)/Duplex(Unknown)
 Device class               : Endpoint Class I
 PoE PSE power source       : Unknown

 LLDP neighbor index : 2064
 Update time         : 417 days, 6 hours, 51 minutes, 49 seconds
 Chassis type        : MAC address
 Chassis ID          : 2cf0-7d11-9a02
 Port ID type        : MAC address
 Port ID             : 2cf0-7d11-9a02
 Time to live        : 3601
 Device class               : Endpoint Class II

LLDP neighbor-information of port 17[GigabitEthernet1/0/17]:
LLDP agent nearest-bridge:
 LLDP neighbor index : 1
 Update time         : 0 days, 0 hours, 3 minutes, 3 seconds
 Chassis type        : MAC address
 Chassis ID          : d8c4-6a1b-0001
 Port ID type        : Interface name
 Port ID             : Gi0/20
 Time to live        : 121
 Port description    : GigabitEthernet 0/20
 System name         : Ruijie
 System description  : 
   Ruijie 10G Ethernet Switch(S5760C-24SFP/8GT8XS-X) By Ruijie Networks, 
   Running on RGOS Software S5760X_RGOS 12.3(1)B0701 (M10462307022020)
 System capabilities supported : Bridge, Router
 System capabilities enabled   : Bridge, Router
 Management address type           : IPv4
 Management address                : 172.16.255.11
 Management address interface type : IfIndex
 Management address interface ID   : 8193
 Management address OID            : 0
 Port VLAN ID(PVID)  : 1
 Maximum frame size         : 1500

LLDP neighbor-information of port 20[GigabitEthernet1/0/20]:
LLDP agent nearest-bridge:
 LLDP neighbor index : 1
 Chassis type        : MAC address
 Chassis ID          : d8c4-6a1b-0002
 Port ID type        : Interface name
 Port ID             : Gi0/20
 System name         : Ruijie
 System capabilities enabled   : Bridge, Router
 Management address                : 172.16.255.12

LLDP neighbor-information of port 30[Ten-GigabitEthernet1/1/2]:
LLDP agent nearest-bridge:
 LLDP neighbor index : 1
 Update time         : 414 days, 15 hours, 54 minutes, 6 seconds
 Chassis type        : MAC address
 Chassis ID          : 58a6-2b7c-9a01
 Port ID type        : Interface name
 Port ID             : Ten-GigabitEthernet1/0/52
 Time to live        : 121
 Port description    : Ten-GigabitEthernet1/0/52 Interface
 System name         : Private-Net-Acc-1F
 System description  : 
   H3C Comware Platform Software, Software Version 7.1.070, Release 6311
   H3C S5130S-52S-HI
 System capabilities supported : Bridge, Router, Customer Bridge, Service Bridge
 System capabilities enabled   : Bridge, Router, Customer Bridge
 Management address type           : IPv4
 Management address                : 172.16.0.2
 Port VLAN ID(PVID)  : 1
 Maximum frame size         : 10240
"""

HUAWEI_LLDP_DETAIL = """
GigabitEthernet0/0/1 has 1 neighbor(s):

Neighbor index : 1
Chassis type   : MAC address
Chassis ID     : 00e0-fc12-3456
Port ID type   : Interface name
Port ID        : GigabitEthernet0/0/2
Port description : To-Core
System name    : SW-Core-01
System description :
HUAWEI S5720 V200R019C10SPC500
System capabilities supported   : bridge,router
System capabilities enabled     : bridge,router
Management address type : ipv4
Management address      : 172.16.255.1
Expired time            : 100s
Port VLAN ID(PVID)      : 10
Maximum frame size      : 1500
"""

CISCO_LLDP_DETAIL = """
Local Intf: Gi0/24
Chassis id: 00e0.fc12.3456
Port id: Gi0/1
Port Description: To-Access
System Name: SW-Core-01
System Description:
Cisco IOS Software [Everest], Catalyst L3 Switch Software
Time remaining: 114 seconds
System Capabilities: B, R
Enabled Capabilities: B
Management Addresses:
    IP: 172.16.255.1
Auto Negotiation - supported, enabled
------------------------------------------------
Local Intf: Gi0/23
Chassis id: 5489.aa00.2871
Port id: Gi0/20
Port Description: GigabitEthernet0/20
System Name - not advertised
System Description - not advertised
Time remaining: 98 seconds
System Capabilities: B, R
Enabled Capabilities: B
Management Addresses - not advertised
Auto Negotiation - supported, enabled
------------------------------------------------
Total entries displayed: 2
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

# H3C display interface brief(格式取自 Comware V7 真机,接口描述与地址为虚构值):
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
RAGG1                UP   UP       172.16.255.2    to-ips
XGE1/0/27            UP   UP       --
Vlan30               UP   UP       172.16.30.254   meeting-room
Vlan40               UP   UP       172.16.40.254
Brief information on interfaces in physical mode:
Link: ADM - administratively down; Stby - standby
Speed/Duplex: auto negotiate, /?/ indicate negotiation result
Interface            Speed   Duplex   Link  PVID  Description
XGE1/0/1             10G(a)  full(a)  up    30    ap-3f
GE1/0/1             1000(a) full(a)  up    30    pc-101
GE1/0/2             --      --       down  30
"""

# Comware V5(旧款 S5500 / S7500 等):命令写法与表头都和 V7 不同。格式取自 H3C 命令
# 手册的示例,数值为虚构
H3C_V5_VERSION = """
H3C Comware Software, Version 5.20, Release 2215
Copyright (c) 2004-2013 Hangzhou H3C Tech. Co., Ltd. All rights reserved.
S5500-EI uptime is 0 weeks, 3 days, 17 hours, 45 minutes

H3C S5500-28C-EI
[SubSlot 0] 24GE+4SFP Hardware Version: VER.B
[Slot 1] MPU(Software) Version: 5.20, Release 2215
"""
# V5 的 display brief interface:两段表头都不带冒号,路由口一段有 Main IP 列
H3C_V5_PORT_BRIEF = """
The brief information of interface(s) under route mode:
Interface        Link  Protocol-link Protocol type  Main IP        Description
Loop0            UP    UP(s)          LOOPBACK       --             --
M-E0/0/0          UP    UP             --             192.168.2.1    --
NULL0             UP    UP(s)          NULL           --             --
Vlan100           DOWN  DOWN           ETHERNET       --             lab-gw
The brief information of interface(s) under bridge mode:
Interface        Link  Speed  Duplex  Link-type  PVID  Description
GE4/2/1          UP    1G(a)  Full(a) access     1000  uplink
GE4/2/2          DOWN  auto   auto    access     1     --
GE4/3/1-4        DOWN  auto   auto    trunk      1     --
"""
# V5 的 display lldp neighbor-information list:图例行 + 系统名在最前的一张表
H3C_V5_LLDP_LIST = """
Chassis ID : * -- --Nearest nontpmr bridge neighbor
             # -- --Nearest customer bridge neighbor
             Default -- -- Nearest bridge neighbor
System Name         Local Interface  Chassis ID        Port ID
LAB-SW-A            GE4/2/1          000f-e200-0100    GigabitEthernet4/2/1
000f-e26b-7c31      GE4/2/2          000f-e26b-7c31    000f-e26b-7c31
"""
# V5 的 display lldp neighbor-information verbose:端口头数字后没有空格,多了几行杂项
H3C_V5_LLDP_VERBOSE = """
LLDP neighbor-information of port 1[GigabitEthernet4/2/1]:
LLDP agent nearest-bridge:
LLDP Neighbor index : 1
Update time : 0 days, 0 hours, 1 minutes, 1 seconds
LLDP mac type : Nearest Bridge
Chassis type : MAC address
Chassis ID : 000f-0055-0002
Port ID type : Interface name
Port ID : GigabitEthernet4/2/1
Time to live : 121
Port description : GigabitEthernet4/2/1 Interface
System name : LAB-SW-A
System description : H3C Comware Platform Software
System capabilities supported : Bridge, Router, Customer Bridge, Service Bridge
System capabilities enabled : Bridge, Router, Customer Bridge
Management address type: ipv4
Management address     : 192.168.2.2
Port VLAN ID(PVID)     : 100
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
    assert ("GE1/0/1", "a0b1-c2d3-e4f5") in by, h3_lldp  # 无系统名 → chassis MAC 作名字
    assert by[("GE1/0/17", "Ruijie")]["neighbor_port"] == "Gi0/20"
    assert by[("XGE1/1/2", "Private-Net-Acc-1F")]["neighbor_port"] == \
        "Ten-GigabitEthernet1/0/52"
    assert len(h3_lldp) == 4, h3_lldp

    # —— LLDP 详细信息解析,以及与简表的合并 ——
    # 接口名缩写规范化:简表用缩写(GE/XGE),详细输出的端口头用全称
    assert canon_ifname("GigabitEthernet1/0/17") == "GE1/0/17"
    assert canon_ifname("Ten-GigabitEthernet1/1/2") == canon_ifname("XGE1/1/2")
    assert canon_ifname("Gi0/20") == canon_ifname("GigabitEthernet0/20")
    assert canon_ifname("FastEthernet0/1") == canon_ifname("Fa0/1")
    assert canon_ifname("XGigabitEthernet0/0/1") == canon_ifname("XGE0/0/1")

    det = parse_lldp_detail_output(H3C_LLDP_VERBOSE, "h3c")
    assert len(det) == 5, det
    ep1, ep2, rj, rj2, wan = det
    assert ep1["ifname"] == "GigabitEthernet1/0/1" and ep1["chassis"] == "a0b1c2d3e4f5"
    # 终端类设备:没有系统名,按 LLDP-MED 设备类别归为 Station
    assert ep1["name"] == "" and ep1["caps"] == "Station" and ep1["mgmt"] == ""
    assert ep2["chassis"] == "2cf07d119a02"
    assert rj["port"] == "Gi0/20" and rj["name"] == "Ruijie"
    assert rj["mgmt"] == "172.16.255.11" and rj["pvid"] == "1"
    assert rj["caps"] == "Bridge,Router", rj["caps"]
    assert "RGOS" in rj["desc"], rj["desc"]          # 系统描述的续行要拼进去
    assert wan["port"] == "Ten-GigabitEthernet1/0/52"
    assert wan["caps"] == "Bridge,Router", wan["caps"]
    assert wan["mgmt"] == "172.16.0.2" and "S5130S-52S-HI" in wan["desc"]

    hw_det = parse_lldp_detail_output(HUAWEI_LLDP_DETAIL, "huawei")
    assert len(hw_det) == 1, hw_det
    assert hw_det[0]["ifname"] == "GigabitEthernet0/0/1"
    assert hw_det[0]["chassis"] == "00e0fc123456" and hw_det[0]["name"] == "SW-Core-01"
    assert hw_det[0]["mgmt"] == "172.16.255.1" and hw_det[0]["pvid"] == "10"
    assert hw_det[0]["caps"] == "Bridge,Router"

    cs_det = parse_lldp_detail_output(CISCO_LLDP_DETAIL, "cisco")
    assert len(cs_det) == 2, cs_det
    assert cs_det[0]["ifname"] == "Gi0/24" and cs_det[0]["mgmt"] == "172.16.255.1"
    assert cs_det[0]["caps"] == "Bridge" and cs_det[0]["chassis"] == "00e0fc123456"
    assert cs_det[1]["name"] == "" and cs_det[1]["mgmt"] == ""
    assert cs_det[1]["chassis"] == "5489aa002871" and cs_det[1]["caps"] == "Bridge"

    # 合并:简表的本端端口是缩写,详细信息是全称,按规范化后的端口名对应
    merged = merge_lldp(parse_lldp_output(H3C_LLDP_LIST), det, "h3c")
    by = {(m["ifname"], m["neighbor_name"]): m for m in merged}
    rj = by[("GE1/0/17", "Ruijie")]
    assert rj["neighbor_chassis"] == "d8c46a1b0001"
    assert rj["neighbor_mgmt"] == "172.16.255.11"
    assert rj["neighbor_caps"] == "Bridge,Router", rj
    assert rj["neighbor_desc"] and rj["neighbor_port"] == "Gi0/20"
    assert by[("GE1/0/20", "Ruijie")]["neighbor_chassis"] == "d8c46a1b0002"
    ep = by[("GE1/0/1", "a0b1-c2d3-e4f5")]
    assert ep["neighbor_chassis"] == "a0b1c2d3e4f5" and ep["neighbor_caps"] == "Station"
    wan = by[("XGE1/1/2", "Private-Net-Acc-1F")]
    assert wan["neighbor_mgmt"] == "172.16.0.2"
    # 同一端口、同一邻居出现两条记录时只保留一条(表上有唯一约束)
    dup = merge_lldp([{"ifname": "GE1/0/17", "neighbor_name": "Ruijie", "neighbor_port": "Gi0/20"},
                      {"ifname": "GE1/0/17", "neighbor_name": "Ruijie", "neighbor_port": "Gi0/21"}], [], "h3c")
    assert len(dup) == 1, dup
    # 思科:详细输出带本端接口时按端口对应
    cm = merge_lldp(parse_lldp_output(CISCO_LLDP), cs_det, "cisco")
    assert cm[0]["neighbor_mgmt"] == "172.16.255.1" and cm[0]["neighbor_caps"] == "Bridge", cm
    # 老版 IOS 的详细输出不带本端接口:按 设备名/chassis + 对端端口 对应
    no_local = "\n".join(l for l in CISCO_LLDP_DETAIL.splitlines()
                         if not l.startswith("Local Intf"))
    cm2 = merge_lldp(parse_lldp_output(CISCO_LLDP),
                     parse_lldp_detail_output(no_local, "cisco"), "cisco")
    assert cm2[0]["neighbor_mgmt"] == "172.16.255.1", cm2
    # 简表为空(或解析漏了)时,详细信息里带本端接口的邻居也要保留
    only = merge_lldp([], det, "h3c")
    assert len(only) == 5 and only[2]["neighbor_name"] == "Ruijie", only
    assert only[0]["neighbor_name"] == "a0b1-c2d3-e4f5"
    # 没有详细信息(老设备不支持该命令)时简表原样保留,新字段为空
    plain = merge_lldp(parse_lldp_output(HUAWEI_LLDP), [], "huawei")
    assert plain[0]["neighbor_mgmt"] == "" and plain[0]["neighbor_caps"] == ""

    # 能力集规范化:各家写法统一,且已经规范化的取值再处理一遍不变(幂等)
    from app.collector import _norm_caps
    caps_cases = {
        "Bridge, WLAN Access Point": "Bridge,AP", "B,R,W": "Bridge,Router,AP",
        "Bridge,AP": "Bridge,AP", "Station Only": "Station", "Telephone": "Phone",
        "Bridge, Router, Customer Bridge, Service Bridge": "Bridge,Router",
    }
    for raw, want in caps_cases.items():
        got = _norm_caps(raw)
        assert got == want and _norm_caps(got) == want, (raw, got, want)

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

    # —— Comware V5:版本识别 + 旧命令(display brief interface / neighbor-information list) ——
    from app.collector import H3C_V5_COMMANDS, LLDP_DETAIL_COMMANDS, _is_comware_v5
    assert _is_comware_v5(H3C_V5_VERSION), "V5 未识别"
    assert _is_comware_v5("H3C S7500E Routing Switch Software Version 5.20, Release 6616")
    assert not _is_comware_v5("H3C Comware Software, Version 7.1.070, Release 1111")
    assert not _is_comware_v5("") and not _is_comware_v5("display version\n Unrecognized command")
    assert H3C_V5_COMMANDS["ports"] == "display brief interface"
    assert H3C_V5_COMMANDS["lldp"] == "display lldp neighbor-information list"
    v5_ports = parse_ports_output(H3C_V5_PORT_BRIEF)
    by_name = {p["ifname"]: p for p in v5_ports}
    assert set(by_name) == {"GE4/2/1", "GE4/2/2", "GE4/3/1-4"}, by_name
    assert by_name["GE4/2/1"] == {"ifname": "GE4/2/1", "link": "up", "pvid": "1000"}
    assert by_name["GE4/2/2"]["link"] == "down" and by_name["GE4/2/2"]["pvid"] == "1"
    v5_list = parse_lldp_output(H3C_V5_LLDP_LIST)
    assert v5_list[0] == {"ifname": "GE4/2/1", "neighbor_name": "LAB-SW-A",
                          "neighbor_port": "GigabitEthernet4/2/1"}, v5_list
    assert v5_list[1]["neighbor_name"] == "000f-e26b-7c31", v5_list
    v5_det = parse_lldp_detail_output(H3C_V5_LLDP_VERBOSE, "h3c")
    assert len(v5_det) == 1 and v5_det[0]["ifname"] == "GigabitEthernet4/2/1", v5_det
    assert (v5_det[0]["mgmt"], v5_det[0]["caps"], v5_det[0]["chassis"]) \
        == ("192.168.2.2", "Bridge,Router", "000f00550002"), v5_det
    v5 = merge_lldp(v5_list, v5_det, "h3c")
    assert v5[0]["neighbor_mgmt"] == "192.168.2.2" and v5[0]["neighbor_caps"] == "Bridge,Router", v5
    assert v5[1]["neighbor_mgmt"] == "" and len(v5) == 2, v5

    print("PARSER TESTS PASSED")

if __name__ == "__main__":
    run()
