# -*- coding: utf-8 -*-
"""数据库版本化迁移回归测试：旧库补 role 列、迁移表不重复、新建库直接记上全部迁移。

运行：python test_migrations.py（用系统临时目录里的 SQLite 文件，不碰正式库）
"""
import os
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text

from app import db
from app.models import User


def applied(engine) -> set:
    """已经记在 schema_migrations 里的迁移版本；表还没建时就是空集。"""
    if "schema_migrations" not in inspect(engine).get_table_names():
        return set()
    with engine.connect() as conn:
        return {str(r[0]) for r in conn.execute(text("SELECT version FROM schema_migrations"))}


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ipam_migration_test_") as d:
        # ---- 旧库：v1.15.x 的 users 表（没有 role，也没有 schema_migrations）----
        engine = create_engine("sqlite:///" + os.path.join(d, "old.db"), future=True)
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(64), "
                    "password_hash VARCHAR(256), must_change_password BOOLEAN, "
                    "display_name VARCHAR(64), created_at DATETIME, updated_at DATETIME)"))
                conn.execute(text(
                    "INSERT INTO users(id, username, password_hash, "
                    "must_change_password) VALUES (1, 'legacy', 'x', 0)"))
            assert "role" not in {c["name"] for c in inspect(engine).get_columns("users")}, \
                "测试前提不成立：旧库里已经有 role 列"

            db.run_migrations(engine)
            cols = {c["name"] for c in inspect(engine).get_columns("users")}
            print("users role column:", "role" in cols)
            with engine.connect() as conn:
                role = conn.execute(text(
                    "SELECT role FROM users WHERE username='legacy'")).scalar()
                count = conn.execute(text(
                    "SELECT COUNT(*) FROM schema_migrations")).scalar()
            print("legacy role:", role, "migrations:", count)
            assert "role" in cols and role == "admin" and count == 2
            # 老账号能按新模型读出来（旧库升级后第一件事就是查用户）
            from sqlalchemy.orm import Session
            with Session(engine) as s:
                assert s.get(User, 1).role == "admin"

            db.run_migrations(engine)  # 第二次不应重复
            assert len(applied(engine)) == 2
            print("MIGRATION TESTS PASSED (legacy database)")
        finally:
            engine.dispose()

        # ---- 新库：建表后跑迁移，两条都记上，再次启动不变 ----
        engine = create_engine("sqlite:///" + os.path.join(d, "new.db"), future=True)
        try:
            db.Base.metadata.create_all(engine)
            assert not applied(engine), "新库在迁移前不该有迁移记录"
            db.run_migrations(engine)
            assert applied(engine) == {"001", "002"}, applied(engine)
            db.run_migrations(engine)
            assert len(applied(engine)) == 2
            print("MIGRATION TESTS PASSED (fresh database)")
        finally:
            engine.dispose()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
