# -*- coding: utf-8 -*-
"""ORM 数据模型。"""
from datetime import datetime
from typing import Optional

from sqlalchemy import (BigInteger, Boolean, DateTime, ForeignKey, Index,
                        Integer, String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class User(Base):
    """系统用户。"""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="admin")
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    display_name: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now,
                                                 onupdate=datetime.now)


class AuditLog(Base):
    """管理员 / 操作员关键动作审计。"""
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_created", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    action: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    target: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Switch(Base):
    """交换机设备。password_enc 为 Fernet 加密后的 SSH 口令。"""
    __tablename__ = "switches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=22)
    vendor: Mapped[str] = mapped_column(String(16), nullable=False, default="huawei")
    username: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    password_enc: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    note: Mapped[Optional[str]] = mapped_column(String(255))
    last_collect_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    last_message: Mapped[Optional[str]] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    arp_entries = relationship("ArpEntry", back_populates="switch",
                               cascade="all, delete-orphan", passive_deletes=True)
    logs = relationship("CollectLog", back_populates="switch",
                        cascade="all, delete-orphan", passive_deletes=True)
    ports = relationship("SwitchPort", back_populates="switch",
                         cascade="all, delete-orphan", passive_deletes=True)
    mac_rows = relationship("MacRow", back_populates="switch",
                            cascade="all, delete-orphan", passive_deletes=True)
    lldp_neighbors = relationship("LldpNeighbor", back_populates="switch",
                                  cascade="all, delete-orphan",
                                  passive_deletes=True)


class Subnet(Base):
    """IP 子网（/20 ~ /24，以 /24 块的 16×16 网格展示）。"""
    __tablename__ = "subnets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    cidr: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    gateway: Mapped[Optional[str]] = mapped_column(String(64))
    description: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    records = relationship("IpRecord", back_populates="subnet",
                           cascade="all, delete-orphan", passive_deletes=True)


class IpRecord(Base):
    """手工登记的 IP 信息（状态：registered 已登记 / reserved 已保留）。

    extra 为 JSON,存放字段管理（IpField）定义的扩展字段值,如
    {"room": "301", "person": "张三"}。
    """
    __tablename__ = "ip_records"
    __table_args__ = (UniqueConstraint("subnet_id", "ip", name="uq_subnet_ip"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    subnet_id: Mapped[int] = mapped_column(ForeignKey("subnets.id", ondelete="CASCADE"),
                                           nullable=False)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="registered")
    hostname: Mapped[Optional[str]] = mapped_column(String(128))
    description: Mapped[Optional[str]] = mapped_column(String(255))
    extra: Mapped[Optional[str]] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now,
                                                 onupdate=datetime.now)

    subnet = relationship("Subnet", back_populates="records")


class IpField(Base):
    """IP 登记扩展字段定义（系统设置 → 字段管理）。"""
    __tablename__ = "ip_fields"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


DEFAULT_IP_FIELDS = [
    ("room", "房间号"),
    ("person", "使用人"),
    ("department", "处室单位"),
    ("terminal_type", "终端类型"),
]


class ArpEntry(Base):
    """交换机 ARP 表项（含历史）。

    覆盖式升级语义:每次采集 upsert,新出现的地址插入,消失的地址保留
    并置 online=False(最近在线时间见 last_seen_at),不删除历史。
    """
    __tablename__ = "arp_entries"
    __table_args__ = (
        Index("ix_arp_ip", "ip"),
        Index("ix_arp_switch", "switch_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    switch_id: Mapped[int] = mapped_column(ForeignKey("switches.id", ondelete="CASCADE"),
                                           nullable=False)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    mac: Mapped[Optional[str]] = mapped_column(String(32))
    vlan: Mapped[Optional[str]] = mapped_column(String(16))
    interface: Mapped[Optional[str]] = mapped_column(String(64))
    expire: Mapped[Optional[str]] = mapped_column(String(16))
    entry_type: Mapped[Optional[str]] = mapped_column(String(16))
    online: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    switch = relationship("Switch", back_populates="arp_entries")


class ArpEvent(Base):
    """IP 设备时间线事件：上线 / 掉线 / MAC 变更。仅记录状态变化，不记录心跳。

    switch_name 为快照（无外键）：交换机被删除后历史事件仍保留可查。
    """
    __tablename__ = "arp_events"
    __table_args__ = (Index("ix_arpev_ip_time", "ip", "occurred_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    event: Mapped[str] = mapped_column(String(16), nullable=False,
                                      default="online")  # online / offline / mac_change
    mac: Mapped[Optional[str]] = mapped_column(String(32))
    old_mac: Mapped[Optional[str]] = mapped_column(String(32))  # 仅 mac_change
    switch_id: Mapped[Optional[int]] = mapped_column(Integer)
    switch_name: Mapped[Optional[str]] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class MacIpChange(Base):
    """MAC 地址变更 IP 记录：两次采集之间同一 MAC 从 A 地址挪到 B 地址
    （A 已离线、B 在线）→ 疑似手动改 IP。仪表盘展示未确认记录，
    人工确认后不再提示；数据保留以备审计。"""
    __tablename__ = "mac_ip_changes"
    __table_args__ = (Index("ix_macchg_pending", "confirmed", "occurred_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mac: Mapped[str] = mapped_column(String(32), nullable=False)
    old_ip: Mapped[str] = mapped_column(String(64), nullable=False)
    new_ip: Mapped[str] = mapped_column(String(64), nullable=False)
    vlan: Mapped[Optional[str]] = mapped_column(String(16))
    switch_name: Mapped[Optional[str]] = mapped_column(String(64))  # 快照
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    confirmed_by: Mapped[Optional[str]] = mapped_column(String(64))


class PortNote(Base):
    """端口用途备注（人工维护）。独立于 switch_ports 存放：
    端口表每次采集全量覆盖重建，备注表不受影响。"""
    __tablename__ = "port_notes"
    __table_args__ = (UniqueConstraint("switch_id", "ifname", name="uq_portnote"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    switch_id: Mapped[int] = mapped_column(ForeignKey("switches.id", ondelete="CASCADE"),
                                           nullable=False)
    ifname: Mapped[str] = mapped_column(String(64), nullable=False)
    remark: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime)


class PortEvent(Base):
    """端口链路状态变化事件（up ↔ down）：采集时与上一轮端口状态对比得出。
    switch_name 为快照。用于仪表盘运行告警展示。"""
    __tablename__ = "port_events"
    __table_args__ = (Index("ix_portev_time", "occurred_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    switch_id: Mapped[int] = mapped_column(ForeignKey("switches.id", ondelete="CASCADE"),
                                           nullable=False)
    switch_name: Mapped[Optional[str]] = mapped_column(String(64))
    ifname: Mapped[str] = mapped_column(String(64), nullable=False)
    old_link: Mapped[str] = mapped_column(String(8), nullable=False, default="down")
    new_link: Mapped[str] = mapped_column(String(8), nullable=False, default="down")
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class InspectReport(Base):
    """巡检报告：周期内的设备变化 / 安全事件 / 网段健康 / 采集状况汇总。
    content 为 JSON 文本；source: auto(定时) / manual(手动)。"""
    __tablename__ = "inspect_reports"
    __table_args__ = (Index("ix_report_created", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    source: Mapped[str] = mapped_column(String(8), nullable=False, default="manual")
    period_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class MonHost(Base):
    """tcping 监控主机（手动导入：IP / 端口 / 名称，TCP 连接探测在线状态）。
    与交换机 ARP 采集互补，用于监控服务器/打印机等不经过采集交换机的设备。"""
    __tablename__ = "mon_hosts"
    __table_args__ = (UniqueConstraint("ip", "port", name="uq_monhost"),
                      Index("ix_monhost_ip", "ip"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    online: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_check_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime)  # 最近在线
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime)


class SwitchPort(Base):
    """交换机物理端口状态（display interface brief，覆盖式更新）。"""
    __tablename__ = "switch_ports"
    __table_args__ = (UniqueConstraint("switch_id", "ifname", name="uq_swport"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    switch_id: Mapped[int] = mapped_column(ForeignKey("switches.id", ondelete="CASCADE"),
                                           nullable=False)
    ifname: Mapped[str] = mapped_column(String(64), nullable=False)
    link: Mapped[str] = mapped_column(String(8), nullable=False, default="down")
    pvid: Mapped[Optional[str]] = mapped_column(String(16))
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    switch = relationship("Switch", back_populates="ports")


class MacRow(Base):
    """交换机 MAC 地址表条目（display mac-address，覆盖式更新）。
    端口 → 终端 MAC 的物理对应,结合 ARP 可得 端口 → IP。"""
    __tablename__ = "mac_rows"
    __table_args__ = (
        UniqueConstraint("switch_id", "mac", "vlan", "ifname", name="uq_macrow"),
        Index("ix_macrows_mac", "mac"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    switch_id: Mapped[int] = mapped_column(ForeignKey("switches.id", ondelete="CASCADE"),
                                           nullable=False)
    mac: Mapped[str] = mapped_column(String(32), nullable=False)
    vlan: Mapped[Optional[str]] = mapped_column(String(16))
    ifname: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    switch = relationship("Switch", back_populates="mac_rows")


class LldpNeighbor(Base):
    """LLDP 邻居（display lldp neighbor brief，覆盖式更新）。
    交换机之间 / 打印机等设备的直连拓扑。"""
    __tablename__ = "lldp_neighbors"
    __table_args__ = (
        UniqueConstraint("switch_id", "ifname", "neighbor_name", name="uq_lldp"),
        Index("ix_lldp_switch", "switch_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    switch_id: Mapped[int] = mapped_column(ForeignKey("switches.id", ondelete="CASCADE"),
                                           nullable=False)
    ifname: Mapped[str] = mapped_column(String(64), nullable=False)
    neighbor_name: Mapped[str] = mapped_column(String(128), nullable=False)
    neighbor_port: Mapped[Optional[str]] = mapped_column(String(64))
    # 以下来自 LLDP 详细信息(v1.15.0 起):老设备不支持该命令或升级前的数据为空
    neighbor_chassis: Mapped[Optional[str]] = mapped_column(String(32))   # 规范化 12 位 MAC
    neighbor_mgmt: Mapped[Optional[str]] = mapped_column(String(64))      # 邻居管理地址(IPv4)
    neighbor_caps: Mapped[Optional[str]] = mapped_column(String(128))     # 能力集 Bridge,Router
    neighbor_desc: Mapped[Optional[str]] = mapped_column(String(255))     # 系统描述
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    switch = relationship("Switch", back_populates="lldp_neighbors")


class CollectLog(Base):
    """采集日志。"""
    __tablename__ = "collect_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    switch_id: Mapped[int] = mapped_column(ForeignKey("switches.id", ondelete="CASCADE"),
                                           nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    message: Mapped[Optional[str]] = mapped_column(Text)
    entry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    switch = relationship("Switch", back_populates="logs")
