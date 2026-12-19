# -*- coding: utf-8 -*-
"""数据库引擎管理。

默认使用本地 SQLite（backend/data/ipam.db，开箱即用）；
可在引导流程或设置页切换为 MySQL（含自动建库、建表与账号迁移）。
配置了 MySQL 但连接失败时，自动回退 SQLite，保证系统可用。
"""
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus

from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker

from .settings import APP_DIR, load_config

Base = declarative_base()

DATA_DIR = APP_DIR / "data"
SQLITE_FILE = DATA_DIR / "ipam.db"

_lock = threading.Lock()
_state = {"engine": None, "session_factory": None, "ready": False,
          "error": None, "fallback": False, "current": None,
          # 本进程创建过的最近几个引擎。被替换掉的旧引擎在销毁时若还有借出的
          # 连接，该连接归还后会留在旧池里保持打开——Windows 下会一直占用
          # SQLite 文件，替换文件（恢复备份）时必须把它一起关掉
          "engines": deque(maxlen=5)}


def build_url(storage: dict, with_database: bool = True) -> str:
    """MySQL 连接 URL。"""
    url = "mysql+pymysql://{}:{}@{}:{}".format(
        quote_plus(storage.get("user", "root")),
        quote_plus(storage.get("password", "")),
        storage.get("host", "127.0.0.1"),
        storage.get("port", 3306),
    )
    if with_database:
        url += "/" + storage.get("database", "ipam")
    return url + "?charset=utf8mb4"


def get_engine():
    return _state["engine"]


def get_session_factory():
    return _state["session_factory"]


def is_ready() -> bool:
    return _state["ready"]


def last_error():
    return _state["error"]


def current_storage() -> str:
    """当前实际使用的存储类型：sqlite / mysql。"""
    return _state["current"] or "sqlite"


def is_fallback() -> bool:
    """配置了 MySQL 但当前运行在 SQLite 回退模式。"""
    return _state["fallback"]


def _install(engine, current: str, fallback: bool = False):
    with _lock:
        old = _state["engine"]
        _state["engine"] = engine
        if engine not in _state["engines"]:
            _state["engines"].append(engine)
        _state["session_factory"] = sessionmaker(
            bind=engine, autoflush=False, autocommit=False,
            expire_on_commit=False, future=True,
        )
        _state["ready"] = True
        _state["error"] = None
        _state["current"] = current
        _state["fallback"] = fallback
    if old is not None:
        try:
            old.dispose()
        except Exception:
            pass


def init_mysql_engine(storage: dict, test: bool = True):
    """创建 MySQL 引擎；test=True 时立即验证连通性。"""
    engine = create_engine(
        build_url(storage),
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=5,
        max_overflow=10,
        future=True,
    )
    if test:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    _install(engine, "mysql")
    return engine


def init_sqlite_engine():
    """创建默认 SQLite 引擎（data/ipam.db）。
    每个连接开启外键约束,使 ondelete=CASCADE 在数据库层生效。"""
    from sqlalchemy import event

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        "sqlite:///{}".format(SQLITE_FILE),
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    _install(engine, "sqlite")
    return engine


def create_tables():
    """在当前引擎上建表。"""
    from . import models  # noqa: F401

    assert _state["engine"] is not None
    Base.metadata.create_all(bind=_state["engine"])


def _migrate_legacy(engine) -> None:
    """为存量数据库补充新增列（create_all 不会给已有表加列）。"""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    tables = set(insp.get_table_names())
    stmts = []
    if "arp_entries" in tables:
        cols = {c["name"] for c in insp.get_columns("arp_entries")}
        if "online" not in cols:
            stmts.append("ALTER TABLE arp_entries ADD COLUMN online "
                         "BOOLEAN NOT NULL DEFAULT 1")
        if "last_seen_at" not in cols:
            stmts.append("ALTER TABLE arp_entries ADD COLUMN last_seen_at DATETIME")
            stmts.append("UPDATE arp_entries SET last_seen_at = collected_at "
                         "WHERE last_seen_at IS NULL")
    if "ip_records" in tables:
        cols = {c["name"] for c in insp.get_columns("ip_records")}
        if "extra" not in cols:
            stmts.append("ALTER TABLE ip_records ADD COLUMN extra TEXT")
    if "lldp_neighbors" in tables:
        # v1.15.0:LLDP 详细信息(管理地址 / Chassis / 能力集 / 系统描述)
        cols = {c["name"] for c in insp.get_columns("lldp_neighbors")}
        for name, typ in (("neighbor_chassis", "VARCHAR(32)"),
                          ("neighbor_mgmt", "VARCHAR(64)"),
                          ("neighbor_caps", "VARCHAR(128)"),
                          ("neighbor_desc", "VARCHAR(255)")):
            if name not in cols:
                stmts.append("ALTER TABLE lldp_neighbors ADD COLUMN {} {}".format(name, typ))
    if not stmts:
        return
    with engine.begin() as conn:
        for s in stmts:
            conn.execute(text(s))


def _migrate_rbac(engine) -> None:
    """旧库 users 表补 role 列；已有账号按管理员处理以保留现有能力。"""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    tables = set(insp.get_table_names())
    if "users" not in tables:
        return
    cols = {c["name"] for c in insp.get_columns("users")}
    if "role" not in cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN role VARCHAR(16) "
                "NOT NULL DEFAULT 'admin'"))
            conn.execute(text(
                "UPDATE users SET role='admin' WHERE role IS NULL OR role=''"))


_MIGRATIONS = (
    ("001", "legacy_columns", _migrate_legacy),
    ("002", "rbac_role", _migrate_rbac),
)


def run_migrations(engine) -> None:
    """按版本执行存量库迁移；迁移表记录已应用版本，重复启动不会重跑。"""
    from sqlalchemy import inspect, text

    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version VARCHAR(32) NOT NULL PRIMARY KEY, "
            "name VARCHAR(128) NOT NULL, applied_at DATETIME)"))
    applied = set()
    with engine.connect() as conn:
        try:
            applied = {str(r[0]) for r in conn.execute(
                text("SELECT version FROM schema_migrations"))}
        except Exception:
            applied = set()
    for version, name, fn in _MIGRATIONS:
        if version in applied:
            continue
        fn(engine)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO schema_migrations(version, name, applied_at) "
                "VALUES (:v, :n, :t)"), {"v": version, "n": name,
                                        "t": datetime.now()})


def schema_status() -> dict:
    """当前 schema 版本与待执行迁移，供状态页/升级预检使用。"""
    engine = _state.get("engine")
    if engine is None:
        return {"current": "", "pending": [], "error": "数据库未连接"}
    try:
        with engine.connect() as conn:
            applied = {str(r[0]) for r in conn.execute(
                text("SELECT version FROM schema_migrations"))}
        pending = [v for v, _, _ in _MIGRATIONS if v not in applied]
        current = max(applied) if applied else ""
        return {"current": current, "pending": pending, "error": ""}
    except Exception as e:
        return {"current": "", "pending": [v for v, _, _ in _MIGRATIONS],
                "error": str(e)}


def seed_ip_fields() -> None:
    """字段定义表为空时写入默认的四个 IP 登记字段。"""
    from .models import DEFAULT_IP_FIELDS, IpField

    Session = _state["session_factory"]
    with Session() as db:
        if db.query(IpField).count() == 0:
            for i, (key, label) in enumerate(DEFAULT_IP_FIELDS):
                db.add(IpField(key=key, label=label, enabled=True, sort=i))
            db.commit()


def post_create():
    """建表后的收尾：版本化迁移 + 默认字段种子。"""
    assert _state["engine"] is not None
    run_migrations(_state["engine"])
    seed_ip_fields()


def dispose_engine():
    """关闭连接池里的全部连接，不重建引擎。

    恢复备份、替换数据库文件之前调用。Windows 下数据库文件只要被任一连接
    打开就无法替换，而 reinit_sqlite_engine() 会立刻重新打开文件，
    不能用它来"释放连接"。

    连历史上被替换掉的旧引擎一起处理：旧引擎销毁时如果还有借出的连接，
    它在归还后会留在旧池里保持打开，成为没人管理的"僵尸"连接。
    """
    with _lock:
        engines = list(_state["engines"])
    for eng in engines:
        try:
            eng.dispose()
        except Exception:
            pass


def reinit_sqlite_engine():
    """数据库文件替换之后重建 SQLite 引擎（新文件上的新连接池 + 存量迁移）。"""
    eng = _state.get("engine")
    if eng is not None:
        try:
            eng.dispose()
        except Exception:
            pass
    init_sqlite_engine()
    post_create()


def copy_all_data(src_engine, dst_engine, batch: int = 500) -> dict:
    """把 src 库的全部表数据复制到 dst 库(建好表结构的空库)。

    ORM/Core 级复制:类型转换(日期/布尔/文本)由 SQLAlchemy 方言层处理;
    按外键依赖序插入(sorted_tables 父表在前),显式保留主键 id;
    目标任一表非空立即拒绝(防覆盖)。单事务提交,失败整体回滚。
    返回 {表名: 行数}。
    """
    from . import models  # noqa: F401 确保全部表已注册
    from sqlalchemy import func, select as _sel

    tables = Base.metadata.sorted_tables
    counts = {}
    with dst_engine.begin() as dst:
        for table in tables:  # 目标必须为空
            if dst.execute(table.select().limit(1)).first() is not None:
                raise RuntimeError(
                    "目标库表 {} 已有数据，拒绝覆盖式迁移".format(table.name))
        for table in tables:
            with src_engine.connect() as src:
                rows = [dict(r._mapping) for r in src.execute(table.select())]
            for i in range(0, len(rows), batch):
                dst.execute(table.insert(), rows[i:i + batch])
            got = dst.execute(_sel(func.count()).select_from(table)).scalar()
            if got != len(rows):
                raise RuntimeError("表 {} 复制校验失败(应 {} 行,实 {} 行)"
                                   .format(table.name, len(rows), got))
            counts[table.name] = len(rows)
    return counts


def seed_admin() -> bool:
    """用户表为空时创建初始管理员 admin / Admin@123。返回是否创建。"""
    from .models import User
    from .security import hash_password

    Session = _state["session_factory"]
    with Session() as db:
        if db.query(User).count() == 0:
            db.add(User(
                username="admin",
                password_hash=hash_password("Admin@123"),
                must_change_password=True,
                display_name="Administrator",
                role="admin",
            ))
            db.commit()
            return True
    return False


def migrate_user(user) -> None:
    """把指定用户（含已修改的密码）迁移到当前引擎，用于切换存储方案。"""
    from .models import User

    Session = _state["session_factory"]
    with Session() as db:
        target = db.query(User).filter(User.username == user.username).first()
        if target is None:
            db.add(User(
                username=user.username,
                password_hash=user.password_hash,
                must_change_password=user.must_change_password,
                display_name=user.display_name,
            ))
        else:
            target.password_hash = user.password_hash
            target.must_change_password = user.must_change_password
            target.display_name = user.display_name
        db.commit()


def startup_from_config() -> bool:
    """进程启动时按配置连接数据库；MySQL 失败自动回退 SQLite。"""
    cfg = load_config()
    storage = cfg.get("storage") or {"type": "sqlite"}
    if storage.get("type") == "mysql":
        try:
            init_mysql_engine(storage, test=True)
            create_tables()
            post_create()
            seed_admin()
            return True
        except Exception as e:  # MySQL 不可用 -> 回退 SQLite
            with _lock:
                _state["error"] = str(e)
            try:
                init_sqlite_engine()
                create_tables()
                post_create()
                seed_admin()
                _state["fallback"] = True
                return True
            except Exception:
                _state["ready"] = False
                return False
    try:
        init_sqlite_engine()
        create_tables()
        post_create()
        seed_admin()
        return True
    except Exception as e:
        with _lock:
            _state["error"] = str(e)
            _state["ready"] = False
        return False


def get_db():
    from .errors import ApiError

    Session = _state["session_factory"]
    if Session is None:
        raise ApiError(503, "DB_NOT_READY", "数据库尚未初始化，请重新启动服务")
    db = Session()
    try:
        yield db
    finally:
        db.close()
