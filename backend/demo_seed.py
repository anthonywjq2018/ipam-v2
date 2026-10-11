# -*- coding: utf-8 -*-
"""演示模式：SQLite 预置演示数据并启动服务（127.0.0.1:8766）。

不依赖 MySQL，用于快速预览界面效果。正式部署请使用 run.py + MySQL。
"""
import random
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as dbmod
from app.security import hash_password, encrypt_secret
import app.main  # noqa: F401  确保 lifespan 与路由已加载


def seed(db_file="demo_data.db"):
    engine = create_engine(
        "sqlite:///{}".format(db_file),
        connect_args={"check_same_thread": False}, future=True,
    )
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False,
                           expire_on_commit=False, future=True)
    dbmod._state.update(engine=engine, session_factory=factory,
                        ready=True, error=None)
    dbmod.Base.metadata.create_all(engine)

    from app.models import ArpEntry, IpRecord, Subnet, Switch, User
    with factory() as s:
        if s.query(User).count() > 0:
            return
        s.add(User(username="admin", password_hash=hash_password("Admin@123"),
                   must_change_password=True, display_name="Administrator"))
        s.add_all([
            Switch(name="SW-Core-01", ip="10.0.0.1", vendor="huawei",
                   username="netops", password_enc=encrypt_secret("Dev@123"),
                   last_collect_at=datetime.now(), last_ok=True,
                   last_message="解析 347 条 ARP 记录"),
            Switch(name="SW-Access-02", ip="10.0.0.2", vendor="h3c",
                   username="netops", password_enc=encrypt_secret("Dev@123"),
                   last_collect_at=datetime.now() - timedelta(hours=2),
                   last_ok=True, last_message="解析 118 条 ARP 记录"),
        ])
        s.add_all([
            Subnet(name="办公网 A 区", cidr="192.168.10.0/24",
                   gateway="192.168.10.1", description="三楼办公区终端网段"),
            Subnet(name="服务器区", cidr="10.0.8.0/22",
                   gateway="10.0.8.1", description="核心业务服务器网段"),
        ])
        s.commit()
        now = datetime.now()
        rnd = random.Random(42)
        entries = []

        def mac(i):
            return "5489{:02x}{:02x}{}" \
                   "".format(i % 256, (i * 7) % 256, format((i * 13) % 65536, "04x"))

        for i in range(2, 165):
            entries.append(ArpEntry(
                switch_id=1, ip="192.168.10.{}".format(i),
                mac=mac(i), vlan="10",
                interface="GE1/0/{}".format(i % 24 + 1), collected_at=now))
        for i in range(2, 120):
            entries.append(ArpEntry(
                switch_id=1, ip="10.0.8.{}".format(i),
                mac=mac(i + 500), vlan="20",
                interface="XGE0/0/{}".format(i % 8 + 1), collected_at=now))
        for i in range(2, 60):
            entries.append(ArpEntry(
                switch_id=2, ip="10.0.9.{}".format(i),
                mac=mac(i + 900), vlan="30",
                interface="GE1/0/{}".format(i % 48 + 1), collected_at=now))
        s.add_all(entries)
        s.add_all([
            IpRecord(subnet_id=1, ip="192.168.10.5", status="reserved",
                     hostname="reserved-printer", description="预留：行政打印机"),
            IpRecord(subnet_id=1, ip="192.168.10.6", status="registered",
                     hostname="web-server-01", description="门户站点（登记备用）"),
            IpRecord(subnet_id=2, ip="10.0.8.2", status="reserved",
                     hostname="db-master", description="核心数据库，禁止占用"),
        ])
        s.commit()


seed()

import uvicorn  # noqa: E402

if __name__ == "__main__":
    uvicorn.run(app=dbmod and __import__("app.main", fromlist=["app"]).app,
                host="127.0.0.1", port=8766, log_level="warning")
