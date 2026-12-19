# -*- coding: utf-8 -*-
"""生成升级包签名所用的 Ed25519 密钥对。

用法：
    python tools/make_upgrade_key.py --out-dir keys

输出 upgrade_private.pem / upgrade_public.pem。私钥只放发布机，公钥配置到
目标机 backend/config.json 的 upgrade_public_key。
"""
import argparse
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main() -> int:
    ap = argparse.ArgumentParser(description="生成升级包 Ed25519 密钥对")
    ap.add_argument("--out-dir", default="keys")
    args = ap.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    private = Ed25519PrivateKey.generate()
    pub = private.public_key()

    priv_path = out / "upgrade_private.pem"
    pub_path = out / "upgrade_public.pem"
    priv_path.write_bytes(private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    pub_path.write_bytes(pub.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ))
    print("私钥（仅发布机保存）：%s" % priv_path)
    print("公钥（配置到目标机）：%s" % pub_path)
    print("配置字段：backend/config.json -> upgrade_public_key（PEM 文本）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

