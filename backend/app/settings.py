# -*- coding: utf-8 -*-
"""本地元配置管理。

- 存储方案 storage：默认 {"type": "sqlite"}（开箱即用）；切换 MySQL 后为
  {"type": "mysql", "host", "port", "user", "password", "database"}
- storage_chosen：引导流程中用户是否已完成"存储方案选择"
- 密钥（JWT / Fernet）首次运行自动生成

所有内容保存在 backend/config.json。
"""
import json
import secrets
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent  # backend/
CONFIG_FILE = APP_DIR / "config.json"

_DEFAULT = {
    "secret_key": None,           # JWT 签名密钥
    "fernet_key": None,           # 交换机口令对称加密密钥
    "storage": {"type": "sqlite"},
    "storage_chosen": False,
}


def _migrate_legacy(cfg: dict) -> dict:
    """兼容旧版本：把顶层 db 字段转换为 storage 结构。"""
    if cfg.get("db") and not cfg.get("storage"):
        cfg["storage"] = {"type": "mysql", **cfg["db"]}
    cfg.pop("db", None)
    return cfg


def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                return _migrate_legacy(cfg)
        except Exception:
            pass
    return dict(_DEFAULT)


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def ensure_keys() -> dict:
    """确保密钥存在，不存在则生成并落盘。"""
    cfg = load_config()
    changed = False
    if not cfg.get("secret_key"):
        cfg["secret_key"] = secrets.token_hex(32)
        changed = True
    if not cfg.get("fernet_key"):
        from cryptography.fernet import Fernet

        cfg["fernet_key"] = Fernet.generate_key().decode()
        changed = True
    if not cfg.get("storage"):
        cfg["storage"] = {"type": "sqlite"}
        changed = True
    if changed:
        save_config(cfg)
    return cfg
