# -*- coding: utf-8 -*-
"""MAC 地址厂商(OUI)识别:取 MAC 前 3 字节查内嵌映射表。"""
from typing import Optional

from .oui_data import OUI_DB

_HEX = set("0123456789abcdefABCDEF")


def vendor_of(mac: Optional[str]) -> Optional[str]:
    """根据 MAC 前 24 位返回厂商名;无法识别返回 None。"""
    if not mac:
        return None
    digits = "".join(c for c in mac if c in _HEX)
    if len(digits) < 6:
        return None
    return OUI_DB.get(digits[:6].upper())


# LLDP 系统描述里的关键字 → 本系统支持采集的厂商代码
_VENDOR_DESC_KEYS = (("comware", "h3c"), ("h3c", "h3c"), ("huawei", "huawei"),
                     ("vrp", "huawei"), ("cisco", "cisco"))


def vendor_code_from_desc(desc: Optional[str]) -> Optional[str]:
    """LLDP 系统描述里认得出的厂商(Comware → h3c、VRP → huawei、Cisco → cisco)。"""
    d = (desc or "").lower()
    return next((code for key, code in _VENDOR_DESC_KEYS if key in d), None)


def vendor_code_from_mac(mac: Optional[str]) -> Optional[str]:
    """MAC 的 OUI 厂商是华为 / 新华三 / 思科之一时返回厂商代码,其余返回 None。"""
    v = (vendor_of(mac) or "").upper()
    if "H3C" in v or "新华三" in v:
        return "h3c"
    if "华为" in v or "HUAWEI" in v:
        return "huawei"
    if "思科" in v or "CISCO" in v:
        return "cisco"
    return None
