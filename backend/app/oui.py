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
