# -*- coding: utf-8 -*-
"""发布副本与升级包共用的读取与生成逻辑：版本号、更新说明、发布清单、签名。

发布清单 release.json 放在发布副本 / 升级包的根目录。「版本升级」上传升级包时据此
读版本号和升级说明，并逐个文件核对 SHA-256；清单可以带 Ed25519 签名
（tools/make_upgrade_key.py 生成密钥对），目标机配置公钥后就能验证包是不是可信发布者出的。

backend/app/upgrade.py 里读清单、解析更新说明的逻辑要和这里保持一致。
"""
import base64
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_NAME = "nebula-ipam"
MANIFEST = "release.json"
NOTES_FILE = "版本信息.txt"
MANIFEST_FORMAT = 2


def detect_version() -> str:
    """版本号以 backend/app/version.py 为准，并与 frontend/index.html 的资源版本（?v=）核对。"""
    py = ROOT / "backend" / "app" / "version.py"
    try:
        m = re.search(r'APP_VERSION\s*=\s*"([\d.]+)"', py.read_text(encoding="utf-8"))
    except OSError:
        m = None
    if not m:
        raise SystemExit("未能从 backend/app/version.py 识别版本号（APP_VERSION）")
    ver = m.group(1)
    html = (ROOT / "frontend" / "index.html").read_bytes().decode("utf-8")
    m2 = re.search(r"\?v=([\d.]+)", html)
    if m2 and m2.group(1) != ver:
        raise SystemExit("版本号不一致：backend/app/version.py=%s，frontend/index.html=%s"
                         % (ver, m2.group(1)))
    return ver


def release_notes(text, version):
    """从 README「更新记录」里取出某个版本的标题和各条要点。返回 (标题, [要点…])。

    标题是「v1.16.0（…）」括号里的那一段；要点去掉 markdown 标记，代码块里的内容不收。
    backend/app/upgrade.py 里有同名函数（给没有清单的旧式发布包用），两处保持一致。"""
    lines = str(text or "").replace("\r\n", "\n").split("\n")
    try:
        start = next(i for i, l in enumerate(lines) if l.strip() == "## 更新记录")
    except StopIteration:
        return "", []
    head = re.compile(r"- \*\*v%s(?![\d.])" % re.escape(version))
    i = next((k for k in range(start, len(lines)) if head.match(lines[k])), None)
    if i is None:
        return "", []
    m = re.search(r"[（(](.*)[）)]", lines[i])
    summary = m.group(1).strip() if m else ""
    out, in_code = [], False
    for line in lines[i + 1:]:
        if line.startswith("- **v") or line.startswith("## "):
            break
        s = line.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not s:
            continue
        if s.startswith("- "):
            out.append(s[2:])
        elif out:
            out[-1] = out[-1].rstrip() + s       # 中文续行直接拼接
    clean = lambda s: re.sub(r"`([^`]*)`", r"\1", s.replace("**", "")).strip()
    return summary, [clean(s) for s in out if clean(s)]


def read_release_notes(version):
    """从本项目的 README 里读指定版本的标题与要点。"""
    try:
        return release_notes((ROOT / "README.md").read_text(encoding="utf-8"), version)
    except OSError:
        return "", []


def file_entries(root: Path, files) -> list:
    """发布清单里的逐文件校验值。清单自身与《版本信息.txt》不参与（清单装不下自己的校验值）。"""
    entries = []
    for rel in files:
        path = Path(root) / rel
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        entries.append({"path": Path(rel).as_posix(), "size": path.stat().st_size,
                        "sha256": h.hexdigest()})
    return entries


def build_manifest(version, entries, summary, notes, commit=""):
    return {
        "app": APP_NAME,
        "format": MANIFEST_FORMAT,
        "version": version,
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "commit": commit,
        "summary": summary,
        "notes": list(notes),
        "requires_restart": True,
        "file_count": len(entries) + 2,          # 另有清单自身与《版本信息.txt》
        "total_size": sum(e["size"] for e in entries),
        "files": entries,
    }


def manifest_json(manifest: dict) -> str:
    return json.dumps(manifest, ensure_ascii=False, indent=2)


def canonical_manifest(manifest: dict) -> bytes:
    """签名覆盖的内容：清单去掉 signature 字段后的规范化 JSON（与 backend/app/upgrade.py 一致）。"""
    body = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(body, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def sign_manifest(manifest: dict, key_path: str, key_id: str = "") -> dict:
    """用 Ed25519 私钥给发布清单签名；私钥只放在发布机，不要拷到服务器上。"""
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    with open(key_path, "rb") as f:
        key = load_pem_private_key(f.read(), password=None)
    manifest["signature"] = {
        "alg": "ed25519",
        "key_id": key_id,
        "value": base64.b64encode(key.sign(canonical_manifest(manifest))).decode("ascii"),
    }
    return manifest


def notes_text(manifest: dict) -> str:
    """《版本信息.txt》里的升级说明部分：没有清单的旧版本也能从这里读到版本和说明。"""
    lines = []
    summary = manifest.get("summary") or ""
    if summary:
        lines.append("  " + summary)
    lines += ["  - " + n for n in manifest.get("notes") or []]
    return "\n".join(lines)
