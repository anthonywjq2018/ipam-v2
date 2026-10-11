# -*- coding: utf-8 -*-
"""为本地 SQLite（data/ipam.db）灌入演示数据：2 子网 + 2 交换机 + ARP + 登记。"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app.db import init_sqlite_engine, create_tables  # noqa: E402
from app.models import ArpEntry, IpRecord, Subnet, Switch  # noqa: E402
from app.security import encrypt_secret  # noqa: E402
from app.settings import ensure_keys  # noqa: E402

ensure_keys()
engine = init_sqlite_engine()
create_tables()
Session = None
from app.db import get_session_factory  # noqa: E402
Session = get_session_factory()

now = datetime.now()
with Session() as s:
    if s.query(Subnet).count() > 0:
        print("已有数据，跳过")
        sys.exit(0)
    s.add_all([
        Subnet(name="办公网 A 区", cidr="192.168.10.0/24", gateway="192.168.10.1",
               description="三楼办公区终端网段"),
        Subnet(name="服务器区", cidr="10.0.8.0/22", gateway="10.0.8.1",
               description="核心业务服务器网段"),
    ])
    s.add_all([
        Switch(name="SW-Core-01", ip="10.0.0.1", vendor="huawei", username="netadmin",
               password_enc=encrypt_secret("Dev@123"), enabled=True,
               last_collect_at=now, last_ok=True,
               last_message="采集成功", note="核心交换机"),
        Switch(name="SW-Access-02", ip="10.0.0.2", vendor="h3c", username="netadmin",
               password_enc=encrypt_secret("Dev@123"), enabled=True,
               last_collect_at=now - timedelta(hours=2), last_ok=False,
               last_message="SSH 连接超时", note="三楼接入"),
    ])
    s.commit()

    entries = []
    for i in range(2, 198):
        entries.append(ArpEntry(
            switch_id=1, ip="192.168.10.{}".format(i),
            mac="5489{:02x}{:02x}{:02x}3c".format(i, i // 256, i // 65536 or 7),
            vlan="10", interface="GE1/0/{}".format(i % 24 + 1), collected_at=now))
    for i in range(2, 90):
        entries.append(ArpEntry(
            switch_id=1, ip="10.0.8.{}".format(i), mac="5489aa{:04x}71".format(i + 30),
            vlan="20", interface="XGE0/0/{}".format(i % 8 + 1), collected_at=now))
    for i in range(2, 40):
        entries.append(ArpEntry(
            switch_id=1, ip="10.0.9.{}".format(i), mac="5489bb{:04x}22".format(i + 60),
            vlan="20", interface="XGE0/0/{}".format(i % 8 + 1), collected_at=now))
    s.add_all(entries)
    s.add_all([
        IpRecord(subnet_id=1, ip="192.168.10.5", status="reserved",
                 hostname="reserved-printer", description="预留·网络打印机"),
        IpRecord(subnet_id=1, ip="192.168.10.6", status="registered",
                 hostname="web-server-01", description="门户站点"),
        IpRecord(subnet_id=1, ip="192.168.10.7", status="registered",
                 hostname="file-server", description="文件服务器"),
        IpRecord(subnet_id=2, ip="10.0.8.2", status="reserved",
                 hostname="db-master", description="核心数据库·禁止占用"),
        IpRecord(subnet_id=2, ip="10.0.8.3", status="registered",
                 hostname="app-server-01", description="应用服务器"),
    ])
    s.commit()

print("演示数据已写入 data/ipam.db")
