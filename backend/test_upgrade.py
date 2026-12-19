# -*- coding: utf-8 -*-
"""在线升级测试：升级包检查、执行器的文件与进程操作、接口，以及真实子进程的端到端。

运行：python test_upgrade.py（全程在临时目录内，不碰 config.json 与 data/ipam.db）

端到端用例把本安装目录的程序文件拷到临时目录、真的跑起来（127.0.0.1 临时端口），
再上传一个「更高版本」的升级包，验证服务自己停掉、换文件、以新版本重新启动；
以及手动回退到上一版本、新版本起不来时自动回滚、同版本重新安装。
v1.16.0 起并入：发布清单与签名、数据库预检、升级记录、维护模式、结果补记审计、MySQL 导出。
设备名、地址、口令全是虚构样例。
"""
import atexit
import base64
import gc
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

RESULTS = []
IS_WIN = sys.platform == "win32"
SRC_ROOT = Path(__file__).resolve().parent.parent      # 本测试所在的安装目录
TMPDIRS = []
E2E_PW = "E2e@Pass456"                                 # 虚构的测试口令
# 本安装目录的版本号（升级包要造得比它高；同版本重装的用例要造得和它一样）
CUR = re.search(r'APP_VERSION\s*=\s*"([^"]+)"',
                (SRC_ROOT / "backend" / "app" / "version.py").read_text(encoding="utf-8")).group(1)

SAMPLE_README = """# Demo

## 更新记录

- **v9.9.9（2099-01-02，新功能·演示）**
  - 新增「演示功能」：上传演示包，
    自动备份并替换文件
  - 修复 `某处` 的 **问题**
- **v9.9.8（2099-01-01）**
  - 修复演示页
"""


def check(name, cond, extra=""):
    ok = bool(cond)
    RESULTS.append(ok)
    print(("  [通过] " if ok else "  [失败] ") + name +
          (("  " + str(extra)[:220]) if (extra and not ok) else ""))
    return ok


def tmpdir(prefix):
    d = Path(tempfile.mkdtemp(prefix=prefix))
    TMPDIRS.append(d)
    return d


atexit.register(lambda: [shutil.rmtree(d, ignore_errors=True) for d in TMPDIRS])


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ================================================================
# 造升级包
# ================================================================
PKG_FILES = {
    "backend/run.py": "print('demo run')\n",
    "backend/app/main.py": 'app = FastAPI(title="Nebula IPAM", version="{ver}")\n',
    "backend/app/db.py": "# demo\n",
    "backend/requirements.txt": "fastapi\n",
    "frontend/index.html": "<html>{ver}</html>\n",
    "frontend/js/app.js": "// demo {ver}\n",
    "tools/upgrade_apply.py": "# demo helper\n",
    "start.bat": "@echo off\r\n",
}


def build_tree(root, version="9.9.9"):
    for rel, text in PKG_FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text.format(ver=version), encoding="utf-8")
    (root / "README.md").write_text(SAMPLE_README, encoding="utf-8")
    return root


def write_manifest(root, version="9.9.9", notes=None, skip=(),
                   summary="2099-01-02，新功能·演示"):
    files = sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                   if p.is_file() and p.relative_to(root).as_posix() != "release.json"
                   and p.relative_to(root).as_posix() not in skip)
    manifest = {"app": "nebula-ipam", "format": 2, "version": version,
                "built_at": "2099-01-02 10:00:00", "commit": "demo000", "summary": summary,
                "requires_restart": True,
                "notes": notes if notes is not None else ["演示升级说明一", "演示升级说明二"],
                "files": [{"path": f, "size": (root / f).stat().st_size,
                           "sha256": sha256(root / f)} for f in files]}
    (root / "release.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return manifest


def zip_tree(src, dst, wrap=None, add=None, drop=()):
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(src.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(src).as_posix()
            if rel not in drop:
                z.write(p, (wrap + "/" + rel) if wrap else rel)
        if wrap:
            z.writestr(wrap + "/", b"")            # 资源管理器压缩时会有目录条目
        for rel, data in (add or {}).items():
            z.writestr(rel, data)
    return dst


def err_of(fn, *a, **kw):
    """返回 (status_code, code)，没抛异常返回 None。"""
    try:
        fn(*a, **kw)
    except Exception as e:
        return (getattr(e, "status_code", None), getattr(e, "code", None) or str(e))
    return None


# ================================================================
def test_versions(upgrade):
    print("[1] 版本号与升级说明")
    pv = upgrade.parse_version
    check("版本号解析", pv("1.15.2") == (1, 15, 2, 1) and pv("v1.15.2 alpha") == (1, 15, 2, 1), pv("v1.15.2 alpha"))
    check("版本号比较", pv("1.15.10") > pv("1.15.9") > pv("1.15.2") and pv("1.16.0") > pv("1.15.99"))
    check("缺省的 minor / patch 按 0", pv("2") == (2, 0, 0, 1) and pv("2.1") == (2, 1, 0, 1))
    check("预发布版排在同号正式版之前", pv("1.16.0-alpha") < pv("1.16.0") < pv("1.16.1") and pv("1.16.0-rc1") < pv("1.16.0"))
    check("认不出的版本号返回 None", pv("beta") is None and pv("") is None and pv(None) is None)
    summary, notes = upgrade.release_notes(SAMPLE_README, "9.9.9")
    check("升级说明：取出该版本的标题（括号里的那段）", summary == "2099-01-02，新功能·演示", summary)
    check("升级说明：取出该版本的各条要点", notes == ["新增「演示功能」：上传演示包，自动备份并替换文件", "修复 某处 的 问题"], notes)
    check("升级说明：不会串到下一个版本", all("演示页" not in n for n in notes))
    check("升级说明：版本不存在返回空", upgrade.release_notes(SAMPLE_README, "1.0.0") == ("", []))
    check("升级说明：v9.9.9 不会误配 v9.9.90",
          upgrade.release_notes(SAMPLE_README.replace("v9.9.9", "v9.9.90"), "9.9.9") == ("", []))
    check("升级说明：没有「更新记录」返回空", upgrade.release_notes("# Demo\n", "9.9.9") == ("", []))
    check("升级说明：代码块里的内容不收", all("pip" not in n for n in upgrade.release_notes(
        SAMPLE_README + "\n```bash\npip install x\n```\n", "9.9.8")[1]))
    here, same = upgrade._compare(CUR)
    check("版本比较：当前版本 → 同版本重装；更高的版本 → 升级",
          same is True and here == upgrade.parse_version(CUR)
          and upgrade._compare("9999.0.0") == ((9999, 0, 0, 1), False))
    check("版本比较：低于当前版本 / 认不出 → 拒绝",
          err_of(upgrade._compare, "1.0.0") == (400, "NOT_NEWER")
          and err_of(upgrade._compare, "beta") == (400, "BAD_PACKAGE"))
    safe = upgrade.safe_rel
    check("路径：普通相对路径", safe("backend/app/main.py") == "backend/app/main.py" and safe("./a//b/") == "a/b")
    check("路径：反斜杠按目录分隔符处理", safe("backend\\app\\main.py") == "backend/app/main.py")
    bad = ["../x.txt", "backend/../../x", "/etc/passwd", "C:/Windows/x", "\\\\server\\share\\x", "a/./../b", "a:x", "a/x.", "a/x /y", "CON", "aux.txt", "a/NUL.txt", "a/<x>", ""]
    check("路径：不安全的路径全部拒绝", all(safe(p) is None for p in bad), [p for p in bad if safe(p) is not None])
    check("保留路径判定", upgrade.is_preserved("backend/config.json") and upgrade.is_preserved("Backend/Data/ipam.db")
          and upgrade.is_preserved(".git/config") and upgrade.is_preserved("backend/backups/a.zip")
          and upgrade.is_preserved("backend/logs/x.log") and not upgrade.is_preserved("backend/app/db.py")
          and not upgrade.is_preserved("backend/config.json.bak"))
    check("危险文件类型", upgrade._dangerous("tools/x.exe") and upgrade._dangerous("run.ps1") and upgrade._dangerous("a/b/c.cmd")
          and not upgrade._dangerous("start.bat") and not upgrade._dangerous("backend/app/a.py")
          and not upgrade._dangerous("wheels/PyYAML-6.0.2-cp310-cp310-win_amd64.whl"))
    info = types.SimpleNamespace(filename="版本信息.txt".encode("gbk").decode("cp437"), flag_bits=0)
    check("zip 文件名：资源管理器压缩的中文名能还原", upgrade._zip_name(info) == "版本信息.txt", repr(upgrade._zip_name(info)))
    info = types.SimpleNamespace(filename="版本信息.txt", flag_bits=0x800)
    check("zip 文件名：带 UTF-8 标志的原样使用", upgrade._zip_name(info) == "版本信息.txt")
    info = types.SimpleNamespace(filename="a\\b\\c.txt", flag_bits=0x800)
    check("zip 文件名：反斜杠统一成斜杠", upgrade._zip_name(info) == "a/b/c.txt")


# ================================================================
def test_inspect(upgrade, base):
    print("[2] 升级包检查")
    src = build_tree(base / "tree")
    write_manifest(src)
    z = zip_tree(src, base / "ok.zip").read_bytes()

    rec = upgrade.inspect_package(z, hashlib.sha256(z).hexdigest(), "demo.zip")
    check("标准发布包：读出版本号", rec["version"] == "9.9.9" and rec["source"] == "manifest", rec["version"])
    check("标准发布包：升级说明来自清单", rec["notes"] == ["演示升级说明一", "演示升级说明二"])
    check("标准发布包：按清单逐个文件校验", rec["verified"] is True)
    check("标准发布包：文件清单", "backend/app/main.py" in rec["files"] and "release.json" in rec["files"]
          and "start.bat" in rec["files"] and rec["file_count"] == len(rec["files"]))
    check("标准发布包：解压到了暂存目录", (upgrade.UPGRADE_DIR / rec["id"] / "new" / "backend" / "run.py").is_file())
    check("标准发布包：built_at / commit", rec["built_at"] == "2099-01-02 10:00:00" and rec["commit"] == "demo000")
    check("标准发布包：还没备份", rec["prepared"] is False and rec["backup"] is None)
    check("标准发布包：标题、包的 SHA-256、原文件名", rec["summary"] == "2099-01-02，新功能·演示"
          and rec["sha256"] == hashlib.sha256(z).hexdigest() and rec["name"] == "demo.zip", (rec["sha256"], rec["name"]))
    check("标准发布包：签名状态、版本高低", rec["signature"]["status"] == "unsigned" and rec["signature"]["ok"] is False
          and rec["lower"] is False and rec["requires_restart"] is True, rec["signature"])
    check("标准发布包：没有 wheels、没有签名都会提示",
          any("wheels" in w for w in rec["warnings"]) and any("未签名" in w for w in rec["warnings"]), rec["warnings"])

    z2 = zip_tree(src, base / "wrapped.zip", wrap="v9.9.9",
                  add={"__MACOSX/x": b"junk", "v9.9.9/Thumbs.db": b"junk"}).read_bytes()
    rec = upgrade.inspect_package(z2)
    check("整个版本目录被压缩：去掉最外层目录", rec["version"] == "9.9.9" and "backend/run.py" in rec["files"]
          and not any(f.startswith("v9.9.9/") for f in rec["files"]), rec["files"][:3])
    check("目录条目、__MACOSX、Thumbs.db 被忽略", not any("__MACOSX" in f or "Thumbs" in f for f in rec["files"]))

    # 暂存目录只留最近一次上传的那份
    dirs = [d.name for d in upgrade.UPGRADE_DIR.iterdir() if d.is_dir()]
    check("暂存目录：旧的上传被清理", dirs == [rec["id"]], dirs)

    z3 = zip_tree(src, base / "data.zip", add={
        "backend/config.json": b'{"secret_key": "HACK"}',
        "backend/data/ipam.db": b"HACK", "backend/backups/x.zip": b"HACK", ".git/config": b"HACK"}).read_bytes()
    rec = upgrade.inspect_package(z3)
    check("包里带着运行数据：忽略不装，并告知", sorted(rec["skipped"]) == sorted(
        [".git/config", "backend/backups/x.zip", "backend/config.json", "backend/data/ipam.db"]), rec["skipped"])
    new_dir = upgrade.UPGRADE_DIR / rec["id"] / "new"
    check("包里带着运行数据：确实没有解压出来",
          not (new_dir / "backend/config.json").exists() and not (new_dir / "backend/data").exists()
          and not (new_dir / ".git").exists())
    check("清单里没有的文件不算「多出来」：仍然校验通过", rec["verified"] is True)
    check("包里带着运行数据：提示里说明忽略了哪些", any("不会安装" in w for w in rec["warnings"]), rec["warnings"])

    # 清单之外的文件：签名只覆盖清单，多出来的文件没有人担保
    e = err_of(upgrade.inspect_package, zip_tree(src, base / "extra.zip",
                                                 add={"backend/app/extra.py": "# sneaky\n"}).read_bytes())
    check("拒收：清单之外的文件", e == (400, "BAD_PACKAGE"), e)
    rec = upgrade.inspect_package(zip_tree(src, base / "meta.zip", add={
        "版本信息.txt": "Nebula IPAM v9.9.9 发布副本\n"}).read_bytes())
    check("根目录的《版本信息.txt》不算清单之外的文件", rec["verified"] is True)
    for f in ("extra.zip", "meta.zip"):
        (base / f).unlink()

    # 上传时先把包里的 Python 文件编译一遍
    broken = build_tree(base / "brokentree")
    (broken / "backend" / "app" / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    write_manifest(broken)
    e = err_of(upgrade.inspect_package, zip_tree(broken, base / "broken.zip").read_bytes())
    check("拒收：包里的 Python 文件有语法错误", e == (400, "BAD_PYTHON"), e)
    (base / "broken.zip").unlink()

    # 清单本身有问题
    for label, mutate in (("格式版本不认识", lambda d: d.update(format=99)),
                          ("不是本系统的清单", lambda d: d.update(app="someone-else")),
                          ("没有版本号", lambda d: d.pop("version"))):
        tree = build_tree(base / ("mf-" + label))
        write_manifest(tree)
        mf = tree / "release.json"
        data = json.loads(mf.read_text(encoding="utf-8"))
        mutate(data)
        mf.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        e = err_of(upgrade.inspect_package, zip_tree(tree, base / "mf.zip").read_bytes())
        check("拒收：清单" + label, e == (400, "BAD_MANIFEST"), e)
    (base / "mf.zip").unlink()

    # 版本高低
    low = build_tree(base / "lowtree", "1.0.0")
    write_manifest(low, "1.0.0")
    rec = upgrade.inspect_package(zip_tree(low, base / "low.zip").read_bytes())
    check("低于当前版本的包：读得出来，但标记为不能升级", rec["lower"] is True
          and err_of(upgrade._compare, rec["version"]) == (400, "NOT_NEWER"))
    (base / "low.zip").unlink()
    same = build_tree(base / "sametree", CUR)
    write_manifest(same, CUR)
    rec = upgrade.inspect_package(zip_tree(same, base / "same.zip").read_bytes())
    check("与当前版本相同的包：允许重新安装并提示", rec["lower"] is False
          and upgrade._compare(rec["version"])[1] is True and any("相同" in w for w in rec["warnings"]), rec["warnings"])
    (base / "same.zip").unlink()

    cases = [
        ("zip slip：../evil.txt", {"../evil.txt": b"x"}, "BAD_ZIP_ENTRY"),
        ("绝对路径", {"/etc/passwd": b"x"}, "BAD_ZIP_ENTRY"),
        ("盘符路径", {"C:/Windows/evil.txt": b"x"}, "BAD_ZIP_ENTRY"),
        ("可执行文件", {"tools/evil.exe": b"MZ"}, "BAD_ZIP_ENTRY"),
        ("动态库", {"backend/app/evil.dll": b"MZ"}, "BAD_ZIP_ENTRY"),
        ("脚本", {"tools/evil.ps1": b"x", "run.cmd": b"x"}, "BAD_ZIP_ENTRY"),
        ("保留设备名", {"backend/NUL.txt": b"x"}, "BAD_ZIP_ENTRY"),
    ]
    for name, add, code in cases:
        e = err_of(upgrade.inspect_package, zip_tree(src, base / "bad.zip", add=add).read_bytes())
        check("拒收：" + name, e == (400, code), e)
    (base / "bad.zip").unlink()

    e = err_of(upgrade.inspect_package, zip_tree(src, base / "miss.zip", drop=("frontend/index.html",)).read_bytes())
    check("拒收：缺少必需文件（不是发布包）", e == (400, "BAD_PACKAGE"), e)
    e = err_of(upgrade.inspect_package, zip_tree(src, base / "less.zip", drop=("backend/app/db.py",)).read_bytes())
    check("拒收：比清单少文件（没把整个目录压进去）", e == (400, "BAD_PACKAGE"), e)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zz:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                data = p.read_bytes()
                if p.relative_to(src).as_posix() == "frontend/js/app.js":
                    data = b"// tampered\n"
                zz.writestr(p.relative_to(src).as_posix(), data)
    e = err_of(upgrade.inspect_package, buf.getvalue())
    check("拒收：文件内容与清单对不上（损坏或被改动）", e == (400, "BAD_PACKAGE"), e)

    e = err_of(upgrade.inspect_package, b"not a zip at all")
    check("拒收：不是 zip", e == (400, "BAD_ZIP"), e)
    e = err_of(upgrade.inspect_package, b"")
    check("空内容", e is not None and e[0] == 400, e)

    # 清单把自己也列了进去（校验值必然对不上）：应当跳过清单自身
    selftree = build_tree(base / "selftree")
    write_manifest(selftree)
    mf = selftree / "release.json"
    data = json.loads(mf.read_text(encoding="utf-8"))
    data["files"].append({"path": "release.json", "size": 1, "sha256": "0" * 64})
    mf.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    rec = upgrade.inspect_package(zip_tree(selftree, base / "self.zip").read_bytes())
    check("清单里列了它自己：跳过清单自身，其余照常校验", rec["verified"] is True and rec["version"] == "9.9.9")
    (base / "self.zip").unlink()

    # 旧式发布包：没有 release.json
    old = build_tree(base / "oldtree")
    (old / "版本信息.txt").write_text(
        "Nebula IPAM v9.9.9 发布副本\n本目录由 tools/make_release.py 生成\n生成时间：2099-01-02 10:00:00\n",
        encoding="utf-8")
    rec = upgrade.inspect_package(zip_tree(old, base / "old.zip").read_bytes())
    check("旧式发布包：版本号取自《版本信息.txt》，升级说明取自 README",
          rec["version"] == "9.9.9" and rec["source"] == "readme" and rec["verified"] is False
          and rec["notes"][0].startswith("新增「演示功能」") and rec["summary"] == "2099-01-02，新功能·演示"
          and rec["requires_restart"] is True, (rec["version"], rec["notes"]))
    check("旧式发布包：built_at 取自「生成时间」", rec["built_at"] == "2099-01-02 10:00:00", rec["built_at"])
    (base / "old.zip").unlink()

    # 更旧：只有 main.py 里的版本号
    bare = build_tree(base / "baretree", "8.8.8")
    rec = upgrade.inspect_package(zip_tree(bare, base / "bare.zip", drop=("README.md",)).read_bytes())
    check("没有任何版本文件：从代码里认版本号", rec["version"] == "8.8.8" and rec["source"] == "code", rec["version"])
    (base / "bare.zip").unlink()
    vpy = build_tree(base / "vpytree", "8.8.8")
    (vpy / "backend" / "app" / "version.py").write_text('APP_VERSION = "7.7.7"\n', encoding="utf-8")
    rec2 = upgrade.inspect_package(zip_tree(vpy, base / "vpy.zip", drop=("README.md",)).read_bytes())
    check("有 version.py 的包：版本号以它为准", rec2["version"] == "7.7.7" and rec2["source"] == "code", rec2["version"])
    (base / "vpy.zip").unlink()
    nosrc = build_tree(base / "nosrctree", "8.8.8")
    (nosrc / "backend/app/main.py").write_text("# no version here\n", encoding="utf-8")
    e = err_of(upgrade.inspect_package, zip_tree(nosrc, base / "nov.zip", drop=("README.md",)).read_bytes())
    check("认不出版本号 → 拒收", e == (400, "BAD_PACKAGE"), e)
    (base / "nov.zip").unlink()

    print("[2b] 升级包签名（Ed25519，可选；强制后没有有效签名的包一律拒收）")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app import settings

    key_a, key_b = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    pem = lambda k: k.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")

    def signed_tree(name, key=key_a, drop_files=False):
        tree = build_tree(base / ("sig-" + name))
        manifest = write_manifest(tree)
        if drop_files:
            manifest.pop("files")
        manifest["signature"] = {"alg": "ed25519", "key_id": "demo", "value": base64.b64encode(
            key.sign(upgrade._canonical_manifest(manifest))).decode("ascii")}
        (tree / "release.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        return tree

    def cfg(**kw):
        settings.CONFIG_FILE.write_text(json.dumps(kw), encoding="utf-8")

    def look(tree, **kw):
        return err_of(upgrade.inspect_package, zip_tree(tree, base / "sig.zip", **kw).read_bytes())

    plain = build_tree(base / "sig-plain")
    write_manifest(plain)

    cfg()                                    # 没有公钥、不强制
    rec = upgrade.inspect_package(zip_tree(signed_tree("a"), base / "sig.zip").read_bytes())
    check("签名：本机没配公钥 → 不算通过，但说明原因", rec["signature"]["ok"] is False
          and rec["signature"]["status"] == "no_public_key", rec["signature"])
    rec = upgrade.inspect_package(zip_tree(plain, base / "sig.zip").read_bytes())
    check("签名：不强制时，未签名的包照常能升级", rec["signature"]["status"] == "unsigned"
          and rec["verified"] is True and any("未签名" in w for w in rec["warnings"]))

    cfg(upgrade_public_key=pem(key_a))
    rec = upgrade.inspect_package(zip_tree(signed_tree("b"), base / "sig.zip").read_bytes())
    check("签名：公钥对得上 → 验签通过", rec["signature"] == {"ok": True, "status": "verified", "message": "签名有效（Ed25519）"},
          rec["signature"])
    e = look(signed_tree("c", key=key_b))
    check("签名：不是这把公钥对应的私钥签的 → 拒收", e == (400, "BAD_SIGNATURE"), e)
    tampered = signed_tree("d")
    data = json.loads((tampered / "release.json").read_text(encoding="utf-8"))
    data["notes"] = ["签完之后被改过的说明"]
    (tampered / "release.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    e = look(tampered)
    check("签名：清单在签名之后被改过 → 拒收", e == (400, "BAD_SIGNATURE"), e)
    e = look(signed_tree("e"), add={"backend/app/sneaky.py": "# 清单之外的文件\n"})
    check("签名：清单之外多出来的文件 → 拒收", e == (400, "BAD_PACKAGE"), e)
    e = look(signed_tree("f", drop_files=True))
    check("签名：签了名却没有文件校验值 → 拒收（否则签名等于没签）", e == (400, "BAD_SIGNATURE"), e)
    hacked = signed_tree("g")
    (hacked / "backend" / "app" / "db.py").write_text("# 改过的文件\n", encoding="utf-8")
    e = look(hacked)
    check("签名：包里的文件被改过 → 拒收", e == (400, "BAD_PACKAGE"), e)
    (base / "sig.zip").unlink()

    cfg(upgrade_public_key=pem(key_a), upgrade_require_signature=True)
    e = look(plain)
    check("强制签名：未签名的包 → 拒收", e == (400, "SIGNATURE_REQUIRED"), e)
    rec = upgrade.inspect_package(zip_tree(signed_tree("h"), base / "sig.zip").read_bytes())
    check("强制签名：签名有效的包照常通过", rec["signature"]["ok"] is True and rec["verified"] is True)
    key_file = base / "pub.pem"
    key_file.write_text(pem(key_a), encoding="utf-8")
    cfg(upgrade_public_key="file:" + str(key_file), upgrade_require_signature=True)
    rec = upgrade.inspect_package(zip_tree(signed_tree("i"), base / "sig.zip").read_bytes())
    check("强制签名：公钥也可以写成 file:路径 指向一个文件", rec["signature"]["status"] == "verified", rec["signature"])
    cfg()

    dirs_before = sorted(d.name for d in upgrade.UPGRADE_DIR.iterdir() if d.is_dir())
    check("拒收的包不留暂存目录", len(dirs_before) <= 2
          and all((upgrade.UPGRADE_DIR / d / "info.json").is_file() for d in dirs_before), dirs_before)

    e = err_of(upgrade._load_staging, "../escape")
    check("任务编号不合法 → 400", e == (400, "BAD_ID"), e)
    e = err_of(upgrade._load_staging, "20990102-100000-abcdef")
    check("任务编号不存在 → 404", e == (404, "NOT_FOUND"), e)
    check("取消上传：暂存目录删除", upgrade.cancel(rec["id"]) == {"ok": True}
          and not (upgrade.UPGRADE_DIR / rec["id"]).exists())
    e = err_of(upgrade._load_staging, rec["id"])
    check("取消后再用 → 404", e == (404, "NOT_FOUND"), e)


# ================================================================
def test_helper(helper, base):
    print("[4] 执行器的文件与进程操作")
    log = lambda msg: None
    install, new, old = base / "h-install", base / "h-new", base / "h-old"
    for d in ("backend/app", "backend/data"):
        (install / d).mkdir(parents=True)
        (new / d).mkdir(parents=True)
    (install / "backend/app/main.py").write_text("old", encoding="utf-8")
    (install / "backend/config.json").write_text("secret", encoding="utf-8")
    (install / "backend/data/ipam.db").write_text("db", encoding="utf-8")
    (new / "backend/app/main.py").write_text("new", encoding="utf-8")
    (new / "backend/app/extra.py").write_text("x", encoding="utf-8")
    (new / "backend/config.json").write_text("HACK", encoding="utf-8")
    (new / "backend/data/ipam.db").write_text("HACK", encoding="utf-8")
    files = ["backend/app/main.py", "backend/app/extra.py", "backend/config.json", "backend/data/ipam.db"]
    installed = helper.install_files(new, install, files, old, log)
    check("换文件：只装程序文件，运行数据跳过", installed == ["backend/app/main.py", "backend/app/extra.py"], installed)
    if IS_WIN:
        # 服务那边每 0.25 秒读一次状态文件等回执；文件被读着时写不进去就会重试，读完立刻写成
        sp = base / "state.json"
        sp.write_text("{}", encoding="utf-8")
        reader = open(str(sp), "r", encoding="utf-8")
        outcome = []

        def _write():
            try:
                helper.write_state(str(sp), id="demo", stage="waiting")
                outcome.append("ok")
            except Exception as e:
                outcome.append(repr(e))

        th = threading.Thread(target=_write)
        th.start()
        time.sleep(0.6)
        waiting = not outcome
        reader.close()
        th.join(20)
        check("状态文件正被读着：写入会等一等，读完就写进去",
              waiting and outcome == ["ok"] and json.loads(sp.read_text(encoding="utf-8"))["stage"] == "waiting",
              outcome)
        outcome = []
        from app import upgrade as up                 # 服务这一侧写状态文件
        saved_state = (up.UPGRADE_DIR, up.STATE_FILE)
        up.UPGRADE_DIR, up.STATE_FILE = base, base / "app-state.json"
        (base / "app-state.json").write_text("{}", encoding="utf-8")
        reader = open(str(base / "app-state.json"), "r", encoding="utf-8")

        def _write_app():
            try:
                up.write_state(id="demo", stage="waiting")
                outcome.append("ok")
            except Exception as e:
                outcome.append(repr(e))

        th = threading.Thread(target=_write_app)
        th.start()
        time.sleep(0.6)
        waiting = not outcome
        reader.close()
        th.join(20)
        (up.UPGRADE_DIR, up.STATE_FILE) = saved_state
        check("服务这一侧写状态文件同样会等一等", waiting and outcome == ["ok"]
              and json.loads((base / "app-state.json").read_text(encoding="utf-8"))["stage"] == "waiting", outcome)
    check("换文件：新内容已就位", (install / "backend/app/main.py").read_text() == "new"
          and (install / "backend/app/extra.py").read_text() == "x")
    check("换文件：配置与数据库原样不动", (install / "backend/config.json").read_text() == "secret"
          and (install / "backend/data/ipam.db").read_text() == "db")
    check("换文件：被覆盖的旧文件留底", (old / "backend/app/main.py").read_text() == "old"
          and not (old / "backend/app/extra.py").exists() and not (old / "backend/config.json").exists())
    helper.restore_files(install, old, installed, log)
    check("回滚：恢复旧内容，新带来的文件删除", (install / "backend/app/main.py").read_text() == "old"
          and not (install / "backend/app/extra.py").exists())

    # 中途失败：把目标位置换成一个同名目录，os.replace 必然被拒
    (install / "backend/app/extra.py").mkdir()
    real_sleep = helper.time.sleep
    helper.time = types.SimpleNamespace(sleep=lambda s: None, time=time.time)
    raised = None
    try:
        helper.install_files(new, install, ["backend/app/main.py", "backend/app/extra.py"], old, log)
    except Exception as e:
        raised = e
    finally:
        helper.time = types.SimpleNamespace(sleep=real_sleep, time=time.time)
    check("换文件中途失败 → 抛出异常", raised is not None, type(raised).__name__)
    check("换文件中途失败 → 已替换的自动恢复", (install / "backend/app/main.py").read_text() == "old")
    check("换文件中途失败 → 不留临时文件", not list(install.rglob("*.upg-tmp")))
    (install / "backend/app/extra.py").rmdir()
    raised = None
    try:
        helper.install_files(new, install, ["backend/app/nothere.py"], base / "h-old2", log)
    except Exception as e:
        raised = e
    check("源文件缺失 → 报错，且什么都没改", isinstance(raised, FileNotFoundError)
          and (install / "backend/app/main.py").read_text() == "old")

    for d in ("backend/app/__pycache__", "backend/data/__pycache__", "backend/logs/__pycache__", ".venv/x/__pycache__", "wheels/__pycache__"):
        (install / d).mkdir(parents=True)
        (install / d / "m.pyc").write_text("x", encoding="utf-8")
    helper.remove_pycache(install, lambda msg: None)
    check("清理字节码：只清程序目录", not (install / "backend/app/__pycache__").exists()
          and (install / "backend/data/__pycache__").exists() and (install / "backend/logs/__pycache__").exists()
          and (install / ".venv/x/__pycache__").exists() and (install / "wheels/__pycache__").exists())

    check("进程：is_alive 对自己和已不存在的进程", helper.is_alive(os.getpid()) is True
          and helper.is_alive(99999999) is False and helper.is_alive(None) is False and helper.is_alive(0) is False)
    if IS_WIN:
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             creationflags=helper.CREATE_NO_WINDOW)
        try:
            check("进程：is_alive 认得出在跑的进程", helper.is_alive(p.pid) is True)
            check("进程：wait_exit 超时返回 False", helper.wait_exit(p.pid, 1) is False)
            check("进程：kill 后 wait_exit 返回 True、句柄失效", helper.kill_pid(p.pid) is None
                  and helper.wait_exit(p.pid, 10) is True and p.poll() is not None
                  and helper.is_alive(p.pid) is False)
        finally:
            p.poll() is None and p.kill()
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            pids = helper.listening_pids(port)
            check("进程：按端口找到监听进程", pids == [os.getpid()], pids)
            check("进程：只认 python 进程", helper._is_python(os.getpid()) is True)
        finally:
            srv.close()
    st = base / "state.json"
    helper.write_state(st, id="a", stage="x")
    helper.write_state(st, stage="y")
    check("状态文件：增量更新", helper.read_json(st) == {"id": "a", "stage": "y"})
    (base / "out.txt").write_text("\n".join("line%d" % i for i in range(50)), encoding="utf-8")
    check("取文件末尾", helper.tail(base / "out.txt", 3).splitlines() == ["line47", "line48", "line49"])
    check("取文件末尾：文件不存在返回空串", helper.tail(base / "nope.txt") == "")
    # 回退时删掉上一版本没有的文件
    (install / "backend/config.json").write_text("secret", encoding="utf-8")
    (install / "frontend").mkdir(exist_ok=True)
    (install / "frontend/added.js").write_text("new-only", encoding="utf-8")
    removed = helper.remove_files(install, ["frontend/added.js", "backend/config.json",
                                            "frontend/never-existed.js"], base / "h-old3", lambda msg: None)
    check("回退：删掉升级带来的文件，运行数据与不存在的跳过",
          removed == ["frontend/added.js"] and not (install / "frontend/added.js").exists()
          and (install / "backend/config.json").read_text() == "secret")
    check("回退：删之前各留一份底", (base / "h-old3/frontend/added.js").read_text() == "new-only"
          and not (base / "h-old3/backend/config.json").exists())
    helper.restore_files(install, base / "h-old3", removed, lambda msg: None)
    check("回退没成功时：被删的文件能放回去", (install / "frontend/added.js").read_text() == "new-only")
    # 说明文件（清单、《版本信息.txt》）不是程序文件，不装进安装目录
    (new / "release.json").write_text("{}", encoding="utf-8")
    (new / "版本信息.txt").write_text("Nebula IPAM v9.9.9 升级包\n", encoding="utf-8")
    installed = helper.install_files(new, install, ["backend/app/main.py", "release.json", "版本信息.txt"],
                                     base / "h-old4", log)
    check("执行器：说明文件不装进安装目录", installed == ["backend/app/main.py"]
          and not (install / "release.json").exists() and not (install / "版本信息.txt").exists(), installed)
    # 升级记录：只更新对应的那一条
    hist = base / "history.json"
    helper.update_history(hist, "nope", stage="done")
    check("升级记录：记录文件不存在时什么都不做", not hist.exists())
    hist.write_text(json.dumps([{"id": "a", "stage": "running"}, {"id": "b", "stage": "running"}]), encoding="utf-8")
    helper.update_history(hist, "a", stage="done", message="升级完成", installed=5, error=None)
    items = helper.read_json(hist)
    check("升级记录：更新对应的那条，值为 None 的字段不动",
          items[0]["stage"] == "done" and items[0]["message"] == "升级完成" and items[0]["installed"] == 5
          and "error" not in items[0]
          and items[1] == {"id": "b", "stage": "running"}, items)
    check("升级后数据库提示", helper.db_warnings({}) == []
          and helper.db_warnings({"database_ready": False, "database_error": "演示"}) == ["新版本已启动，但数据库没有连上：演示"]
          and len(helper.db_warnings({"database_ready": True, "fallback": True})) == 1)
    check("升级后状态：读不到返回空字典", helper.status_info({"host": "127.0.0.1", "port": free_port()}) == {})
    check("执行器：参数不全 / 计划文件读不了 → 退出码 2，不做任何事",
          helper.main(["x"]) == 2 and helper.main(["x", str(base / "nope-plan.json")]) == 2)


# ================================================================
def test_release_tool(upgrade):
    """tools/make_release.py 与 release_common.py：发布副本收哪些文件、清单怎么生成、签名怎么签
    （必须与 backend/app/upgrade.py 里校验的那一头对得上）。"""
    print("[3] 发布清单的生成")
    import sys as _sys
    spec = importlib.util.spec_from_file_location("make_release", str(SRC_ROOT / "tools" / "make_release.py"))
    mr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mr)
    rc = _sys.modules["release_common"]
    saved = (mr.ROOT, rc.ROOT)
    try:
        mr.ROOT = build_tree(tmpdir("ipam-upg-rel-"), "1.15.9")
        rc.ROOT = mr.ROOT
        (mr.ROOT / "release.json").write_text('{"stale": true}', encoding="utf-8")
        (mr.ROOT / "版本信息.txt").write_text("stale", encoding="utf-8")
        (mr.ROOT / "upgrade.json").write_text("stale", encoding="utf-8")
        (mr.ROOT / "backend" / "config.json").write_text('{"secret_key": "HACK"}', encoding="utf-8")
        (mr.ROOT / "backend" / "data").mkdir()
        (mr.ROOT / "backend" / "data" / "ipam.db").write_bytes(b"db")
        (mr.ROOT / "backend" / "app" / "__pycache__").mkdir()
        (mr.ROOT / "backend" / "app" / "__pycache__" / "m.pyc").write_bytes(b"x")
        files, _skipped = mr.collect()
        names = [p.as_posix() for p in files]
        check("发布副本不带运行数据、密钥与字节码", "backend/config.json" not in names
              and not any(n.startswith(("backend/data/", "backend/app/__pycache__/")) for n in names), names)
        check("发布副本不带上次生成的清单 / 说明文件",
              not any(n in ("release.json", "版本信息.txt", "upgrade.json") for n in names), names)
        check("发布副本带上了升级执行器", "tools/upgrade_apply.py" in names)
        readme = SAMPLE_README.replace("9.9.9", "1.15.9").replace("9.9.8", "1.15.8")
        (mr.ROOT / "README.md").write_text(readme, encoding="utf-8")
        summary, notes = rc.release_notes(readme, "1.15.9")
        check("make_release 与 upgrade.release_notes 提取结果一致",
              (summary, notes) == upgrade.release_notes(readme, "1.15.9") and notes
              and "新增「演示功能」" in notes[0] and summary == "2099-01-02，新功能·演示", (summary, notes))
        entries = rc.file_entries(mr.ROOT, files)
        manifest = rc.build_manifest("1.15.9", entries, summary, notes, "abc1234")
        (mr.ROOT / "release.json").write_text(rc.manifest_json(manifest), encoding="utf-8")
        # 校验时给的文件列表就是发布副本里真正会解压出来的那些（运行数据、密钥、字节码不会带进去）
        check("make_release 生成的清单能被升级包校验接受",
              upgrade._verify_manifest(mr.ROOT, json.loads((mr.ROOT / "release.json").read_text(encoding="utf-8")),
                                       names) is True)
        check("清单：应用标识、版本、标题、文件数、提交号、升级需要重启",
              manifest["app"] == "nebula-ipam" and manifest["version"] == "1.15.9"
              and manifest["file_count"] == len(entries) + 2 and manifest["commit"] == "abc1234"
              and manifest["summary"] == summary and manifest["requires_restart"] is True, manifest["file_count"])

        # 版本号以 version.py 为准，并和 index.html 核对
        (mr.ROOT / "backend" / "app" / "version.py").write_text(
            '# -*- coding: utf-8 -*-\nAPP_VERSION = "1.15.9"\n', encoding="utf-8")
        idx = mr.ROOT / "frontend" / "index.html"

        def html(v):
            idx.write_text('<link rel="stylesheet" href="css/style.css?v=%s">\n' % v, encoding="utf-8")

        html("1.15.9")
        check("版本号：version.py 与 index.html 一致时读出来", rc.detect_version() == "1.15.9" and mr.detect_version() == "1.15.9")
        html("1.15.8")
        try:
            rc.detect_version()
            e = None
        except SystemExit:                     # SystemExit 不是 Exception 的子类，要单独接
            e = (None, "SystemExit")
        check("版本号：两处不一致时直接报错，不出带错版本号的包", e is not None and e[1] == "SystemExit", e)
        html("1.15.9")

        # 签名：工具这一头怎么签，应用那一头就得能验
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        priv = Ed25519PrivateKey.generate()
        key_path = mr.ROOT.parent / "demo_private.pem"
        key_path.write_bytes(priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()))
        signed = rc.sign_manifest(json.loads(json.dumps(manifest)), str(key_path), "test-key")
        check("签名：清单带上 Ed25519 签名（64 字节）", signed["signature"]["alg"] == "ed25519"
              and signed["signature"]["key_id"] == "test-key"
              and len(base64.b64decode(signed["signature"]["value"])) == 64)
        pub_pem = priv.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
        saved_sc = upgrade.signature_config
        upgrade.signature_config = lambda: (pub_pem, True, "config")
        try:
            res = upgrade._check_signature(signed)
            check("签名：工具签的，应用验得过", res[0] is True and res[1] == "verified", res)
            res = err_of(upgrade._check_signature, dict(signed, notes=["改过的说明"]))
            check("签名：工具签完再改清单，应用拒绝", res == (400, "BAD_SIGNATURE"), res)
        finally:
            upgrade.signature_config = saved_sc
        (mr.ROOT / "版本信息.txt").write_text(rc.notes_text(signed), encoding="utf-8")
        check("《版本信息.txt》里的升级说明与清单一致",
              "新增「演示功能」" in (mr.ROOT / "版本信息.txt").read_text(encoding="utf-8"))
    finally:
        mr.ROOT, rc.ROOT = saved


# ================================================================
def test_api(upgrade, base):
    print("[5] 接口（不上传真进程）")
    CUR = upgrade.APP_VERSION          # 当前运行的版本号
    from fastapi.testclient import TestClient
    from app import db as dbmod
    from app import backup as bkmod
    from app import settings
    from app.main import app

    saved_db = (dbmod.DATA_DIR, dbmod.SQLITE_FILE, bkmod.DB_FILE, bkmod.BACKUP_DIR,
                settings.CONFIG_FILE)
    saved_up = (upgrade.ROOT_DIR, upgrade.UPGRADE_DIR, upgrade.STATE_FILE, upgrade.LOG_FILE,
                upgrade.HELPER_SRC, upgrade.CONFIG_FILE, upgrade._launch_helper,
                upgrade._schedule_exit, upgrade.HISTORY_FILE)
    launched = []
    try:
        (base / "api/data").mkdir(parents=True)
        dbmod.DATA_DIR = base / "api/data"
        dbmod.SQLITE_FILE = dbmod.DATA_DIR / "ipam.db"
        bkmod.DB_FILE = dbmod.SQLITE_FILE
        bkmod.BACKUP_DIR = base / "api/backups"
        settings.CONFIG_FILE = base / "api/config.json"
        settings.CONFIG_FILE.write_text(json.dumps({"storage": {"type": "sqlite"}}),
                                        encoding="utf-8")
        upgrade.ROOT_DIR = base / "api/install"            # 安装目录
        build_tree(upgrade.ROOT_DIR, CUR)
        upgrade.UPGRADE_DIR = dbmod.DATA_DIR / "upgrade"
        upgrade.STATE_FILE = upgrade.UPGRADE_DIR / "state.json"
        upgrade.HISTORY_FILE = upgrade.UPGRADE_DIR / "history.json"
        upgrade.LOG_FILE = base / "api/logs/upgrade.log"
        upgrade.HELPER_SRC = upgrade.ROOT_DIR / "tools" / "upgrade_apply.py"
        upgrade.CONFIG_FILE = settings.CONFIG_FILE

        def audit_rows(action):
            from app.models import AuditLog
            with dbmod.get_session_factory()() as s:
                return [(r.username, r.role, r.target, r.ip) for r in
                        s.query(AuditLog).filter(AuditLog.action == action).order_by(AuditLog.id).all()]

        def fake_launch(helper, work, plan):
            launched.append((Path(helper), Path(work), plan))

        upgrade._launch_helper = fake_launch
        upgrade._schedule_exit = lambda sid, *a, **k: launched.append(sid)

        with TestClient(app) as client:
            r = client.get("/api/setup/status")
            check("setup/status 带上版本号", r.json().get("version") == app.version == CUR, r.json().get("version"))
            r = client.get("/api/upgrade/info")
            check("未登录 → 401", r.status_code == 401)
            r = client.post("/api/upgrade/inspect", files={"file": ("x.zip", b"PK", "application/zip")})
            check("未登录不能上传升级包", r.status_code == 401)

            tok = client.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}).json()["token"]
            H = {"Authorization": "Bearer " + tok}
            r = client.post("/api/auth/change-password", headers=H,
                            json={"old_password": "Admin@123", "new_password": E2E_PW})
            client.post("/api/setup/storage", json={"type": "sqlite"}, headers=H)
            r = client.get("/api/upgrade/info", headers=H)
            d = r.json()
            check("info：支持在线升级、带当前版本", r.status_code == 200 and d["supported"] is True
                  and d["current_version"] == CUR, d)
            check("info：还没有升级记录", d["last"] is None and d["in_progress"] is False and d["rollback_to"] is None)
            check("info：带数据库预检和签名设置", d["db"]["ok"] is True and d["db"]["storage"] == "sqlite"
                  and d["security"]["require_signature"] is False and d["maintenance"]["active"] is False, str(d.get("db"))[:200])
            r = client.get("/api/audit", headers=H)
            check("审计：登录已经记下（账号、角色、来源地址）", r.status_code == 200
                  and any(x["action"] == "login" and x["username"] == "admin" and x["role"] == "admin"
                          and x["ip"] == "testclient" for x in r.json()["items"]), r.text[:160])

            src = build_tree(base / "api/tree")
            write_manifest(src)
            pkg = zip_tree(src, base / "api/pkg.zip").read_bytes()
            r = client.post("/api/upgrade/inspect", headers=H,
                            files={"file": ("pkg.zip", pkg, "application/zip")})
            d = r.json()
            check("inspect：返回版本、说明、校验结果", r.status_code == 200 and d["version"] == "9.9.9"
                  and d["newer"] is True and d["verified"] is True and d["notes"] == ["演示升级说明一", "演示升级说明二"]
                  and d["current_version"] == CUR and d["file_count"] > 0
                  and d["same"] is False and d["lower"] is False and d["db"]["ok"] is True
                  and d["signature"]["status"] == "unsigned" and d["sha256"] == hashlib.sha256(pkg).hexdigest()
                  and d["name"] == "pkg.zip" and any("wheels" in w for w in d["warnings"]), str(d)[:260])
            check("inspect：不把整份文件清单回给页面", "files" not in d)
            sid = d["id"]
            r = client.post("/api/upgrade/apply", headers=H, json={"id": sid})
            check("没做升级前备份就直接升级 → 400", r.status_code == 400 and r.json()["code"] == "NOT_PREPARED")
            real_pb, seen = upgrade._pre_backup, []       # 备份进行时写接口是不是冻结着
            upgrade._pre_backup = lambda db_, target="": (seen.append(upgrade.maintenance.is_active()),
                                                          real_pb(db_, target))[1]
            try:
                r = client.post("/api/upgrade/prepare", headers=H, json={"id": sid})
            finally:
                upgrade._pre_backup = real_pb
            d = r.json()
            check("prepare：生成升级前备份", r.status_code == 200 and (d["backup"] or "").startswith("pre-upgrade-"), str(d)[:160])
            check("prepare：备份期间处于维护模式，备份完成就解除", seen == [True]
                  and upgrade.maintenance.is_active() is False, seen)
            check("prepare：带回数据库预检结果", d["db"]["ok"] is True and d["db"]["storage"] == "sqlite", str(d.get("db"))[:160])
            check("prepare：备份文件确实在备份目录里", (bkmod.BACKUP_DIR / d["backup"]).is_file())
            r = client.get("/api/backup/list", headers=H).json()["items"]
            check("prepare：备份列表里类型是「升级前备份」", any(x["name"].startswith("pre-upgrade-")
                                                         and x["kind"] == "pre-upgrade" for x in r))
            check("prepare：配置文件另存了一份", (upgrade.UPGRADE_DIR / sid / "config.json.bak").is_file())
            r = client.post("/api/upgrade/prepare", headers=H, json={"id": sid})
            check("prepare：重复调用不重复备份",
                  len(list((bkmod.BACKUP_DIR).glob("pre-upgrade-*.zip"))) == 1)
            r = client.post("/api/upgrade/apply", headers=H, json={"id": sid})
            check("apply：受理", r.status_code == 200 and r.json() == {"ok": True, "id": sid}, r.text[:120])
            rw = client.post("/api/subnets", headers=H, json={"name": "维护中不该建出来", "cidr": "172.16.249.0/24"})
            check("apply：受理后进入维护模式，别的写请求被挡回（只读不受影响）",
                  rw.status_code == 409 and rw.json()["code"] == "MAINTENANCE"
                  and client.get("/api/subnets", headers=H).status_code == 200, rw.text[:120])
            upgrade.maintenance.end()        # 真实流程里旧进程随即被换成新进程，维护标记跟着消失
            hist = client.get("/api/upgrade/history", headers=H).json()["items"]
            check("history：确认升级时记下一条（执行中）", hist and hist[0]["id"] == sid and hist[0]["stage"] == "running"
                  and hist[0]["action"] == "upgrade" and hist[0]["by"] == "admin" and hist[0]["package"] == "pkg.zip"
                  and hist[0]["sha256"] == hashlib.sha256(pkg).hexdigest() and hist[0]["verified"] is True
                  and hist[0]["backup"], str(hist)[:240])
            check("审计：谁发起了哪次升级（带来源地址）", audit_rows("upgrade.apply") == [("admin", "admin", "v9.9.9", "testclient")],
                  audit_rows("upgrade.apply"))
            check("apply：拉起执行器（用副本）", len(launched) == 2 and launched[1] == sid
                  and launched[0][0].name == "helper.py" and launched[0][0].is_file()
                  and (launched[0][1] / "plan.json").is_file(), launched[1:])
            check("apply：执行器一接手（状态离开 launching）才允许停服务",
                  upgrade._wait_helper(sid, timeout=0.3)[0] is False
                  and upgrade.read_state()["stage"] == "launching")
            upgrade.write_state(stage="waiting")
            check("apply：执行器回执 waiting 后放行", upgrade._wait_helper(sid, timeout=2)[0] is True)
            plan = launched[0][2]
            check("plan：安装目录、监听地址、文件清单", plan["install_dir"] == str(upgrade.ROOT_DIR)
                  and plan["host"] == upgrade.bind_host() and plan["port"] == upgrade.bind_port()
                  and "backend/app/main.py" in plan["files"] and plan["app_pid"] == os.getpid()
                  and plan["from_version"] == CUR and plan["to_version"] == "9.9.9"
                  and plan["backup"] and plan["by"] == "admin" and plan["rollback"] is False, str(plan)[:200])
            check("apply：plan.json 落盘，状态由执行器接手", (upgrade.UPGRADE_DIR / sid / "plan.json").is_file()
                  and upgrade.read_state()["id"] == sid)
            r = client.post("/api/upgrade/apply", headers=H, json={"id": sid})
            check("升级进行中再次升级 → 409", r.status_code == 409 and r.json()["code"] == "UPGRADE_BUSY")
            r = client.post("/api/upgrade/cancel", headers=H, json={"id": sid})
            check("升级进行中不能取消 → 409", r.status_code == 409)
            d = client.get("/api/upgrade/info", headers=H).json()
            check("info：显示进行中", d["in_progress"] is True and d["last"]["stage"] == "waiting")
            d = client.get("/api/upgrade/status", headers=H).json()
            check("status：带当前版本与状态", d["current_version"] == CUR and d["state"]["id"] == sid)
            r = client.post("/api/upgrade/rollback", headers=H)
            check("没有升级成功的记录时不能回退 → 400", r.status_code == 400 and r.json()["code"] == "NO_ROLLBACK")

            # 模拟执行器跑完：状态 done，留有 old/
            old_dir = upgrade.UPGRADE_DIR / sid / "old" / "backend" / "app"
            old_dir.mkdir(parents=True)
            (old_dir / "main.py").write_text("old", encoding="utf-8")
            upgrade.write_state(stage="done", from_version=CUR, to_version="9.9.9", installed=5,
                                added=["frontend/new.js"])
            upgrade._update_history(sid, stage="done", installed=5)
            hist = client.get("/api/upgrade/history", headers=H).json()["items"]
            check("history：执行器结束后把结果补上", hist and hist[0]["id"] == sid and hist[0]["stage"] == "done"
                  and hist[0]["installed"] == 5 and hist[0]["at"], str(hist)[:200])
            d = client.get("/api/upgrade/info", headers=H).json()
            check("info：升级成功后提供回退到上一版本", d["in_progress"] is False and d["rollback_to"] == CUR
                  and d["last"]["stage"] == "done" and d["last"]["old_dir"])
            check("审计：读到升级信息时把结果补记进操作审计（只记一次）",
                  audit_rows("upgrade.done") == [("admin", "admin", "v9.9.9", "testclient")]
                  and upgrade.read_state().get("audited") is True
                  and len(audit_rows("upgrade.done")) == 1, audit_rows("upgrade.done"))
            launched.clear()
            r = client.post("/api/upgrade/rollback", headers=H)
            check("rollback：受理", r.status_code == 200 and r.json().get("ok") and r.json().get("to_version") == CUR, r.text[:120])
            upgrade.maintenance.end()
            plan = launched[0][2]
            check("rollback：用上次的 old/ 当来源、目标版本是升级前的版本", plan["rollback"] is True
                  and plan["new_dir"] == str(upgrade.UPGRADE_DIR / sid / "old")
                  and plan["files"] == ["backend/app/main.py"] and plan["to_version"] == CUR
                  and plan["remove"] == ["frontend/new.js"]
                  and plan["backup"] and plan["id"] != sid, str(plan)[:200])
            upgrade.write_state(id=plan["id"], stage="done", rollback=True, from_version="9.9.9", to_version=CUR)
            d = client.get("/api/upgrade/info", headers=H).json()
            check("info：回退之后不再提供回退", d["rollback_to"] is None)
            n = len(list((bkmod.BACKUP_DIR).glob("pre-upgrade-*.zip")))
            r = client.post("/api/upgrade/rollback", headers=H)
            check("rollback：没有可回退的升级 → 400", r.status_code == 400 and r.json()["code"] == "NO_ROLLBACK")
            check("rollback 被拒时不产生备份", len(list((bkmod.BACKUP_DIR).glob("pre-upgrade-*.zip"))) == n)

            # 执行器拉不起来：必须报错、状态不能停在「进行中」、更不能去停服务
            upgrade.write_state(id="20990102-000000-ffffff", stage="failed")
            launched.clear()
            src2 = build_tree(base / "api/tree2")
            write_manifest(src2)
            r = client.post("/api/upgrade/inspect", headers=H,
                            files={"file": ("pkg.zip", zip_tree(src2, base / "api/pkg2.zip").read_bytes(), "application/zip")})
            sid2 = r.json()["id"]
            client.post("/api/upgrade/prepare", headers=H, json={"id": sid2})

            def broken_launch(helper, work, plan):
                raise OSError("demo: cannot spawn")

            upgrade._launch_helper = broken_launch
            r = client.post("/api/upgrade/apply", headers=H, json={"id": sid2})
            check("执行器拉不起来 → 500，说明服务没有被停", r.status_code == 500
                  and r.json()["code"] == "UPGRADE_LAUNCH_FAILED" and "照常运行" in r.json()["detail"], r.text[:160])
            check("执行器拉不起来：状态记为失败（不算进行中）", upgrade.read_state()["id"] == sid2
                  and upgrade.read_state()["stage"] == "failed" and launched == [])
            upgrade._launch_helper = fake_launch
            d = client.get("/api/upgrade/info", headers=H).json()
            check("执行器拉不起来：之后还能再次升级", d["in_progress"] is False)

            # 版本不高于当前
            old_pkg = build_tree(base / "api/oldtree", "1.0.0")
            write_manifest(old_pkg, "1.0.0")
            r = client.post("/api/upgrade/inspect", headers=H,
                            files={"file": ("old.zip", zip_tree(old_pkg, base / "api/old.zip").read_bytes(), "application/zip")})
            d = r.json()
            check("inspect：旧版本包 newer=False、lower=True", r.status_code == 200 and d["newer"] is False
                  and d["lower"] is True, str(d)[:120])
            r = client.post("/api/upgrade/prepare", headers=H, json={"id": d["id"]})
            check("版本不高于当前 → 不让升级", r.status_code == 400 and r.json()["code"] == "NOT_NEWER", r.text[:120])
            r = client.post("/api/upgrade/inspect", headers=H, files={"file": ("x.zip", b"not-a-zip", "application/zip")})
            check("inspect：不是 zip → 400", r.status_code == 400 and r.json()["code"] == "BAD_ZIP", r.text[:120])
            r = client.post("/api/upgrade/inspect", headers=H, files={"file": ("x.zip", b"", "application/zip")})
            check("inspect：空文件 → 400", r.status_code == 400 and r.json()["code"] == "EMPTY_FILE", r.text[:120])
            big = client.get("/api/upgrade/info", headers=H).json()
            check("info：告知上传上限", big["max_upload_mb"] == 400)
            saved_max = upgrade.MAX_ZIP
            upgrade.MAX_ZIP = 5
            try:
                r = client.post("/api/upgrade/inspect", headers=H,
                                files={"file": ("x.zip", b"x" * 10, "application/zip")})
            finally:
                upgrade.MAX_ZIP = saved_max
            check("inspect：超过大小上限 → 413", r.status_code == 413 and r.json()["code"] == "TOO_LARGE", r.text[:120])
            # 数据库预检不通过：不能升级，也不能回退
            real_check = upgrade.database_check
            r = client.post("/api/upgrade/inspect", headers=H, files={"file": (
                "pre.zip", zip_tree(src, base / "api/pre.zip").read_bytes(), "application/zip")})
            d = r.json()
            upgrade.database_check = lambda: dict(real_check(), ok=False, warning="演示：缺少核心表：users")
            try:
                r = client.post("/api/upgrade/prepare", headers=H, json={"id": d["id"]})
                n_bk = len(list((bkmod.BACKUP_DIR).glob("pre-upgrade-*.zip")))
                rb_id = "20990102-000000-00aa01"            # 让「有可回退的升级」成立：旧文件在、状态是升级成功
                rb_old = upgrade.UPGRADE_DIR / rb_id / "old" / "backend" / "app"
                rb_old.mkdir(parents=True)
                (rb_old / "main.py").write_text("old", encoding="utf-8")
                upgrade.write_state(id=rb_id, stage="done", rollback=False, from_version="1.0.0", to_version="9.9.9")
                r2 = client.post("/api/upgrade/rollback", headers=H)
                stuck = len(list((bkmod.BACKUP_DIR).glob("pre-upgrade-*.zip")))
            finally:
                upgrade.database_check = real_check
                upgrade.write_state(id=sid2, stage="failed")
            check("prepare：数据库预检不通过 → 409", r.status_code == 409 and r.json()["code"] == "DB_CHECK_FAILED", r.text[:120])
            check("rollback：数据库预检不通过 → 409，不产生备份", r2.status_code == 409
                  and r2.json()["code"] == "DB_CHECK_FAILED" and stuck == n_bk, r2.text[:120])

            # 与当前版本相同的包：允许重新安装
            same_src = build_tree(base / "api/sametree", CUR)
            write_manifest(same_src, CUR)
            r = client.post("/api/upgrade/inspect", headers=H, files={"file": (
                "same.zip", zip_tree(same_src, base / "api/same.zip").read_bytes(), "application/zip")})
            d = r.json()
            check("inspect：同版本的包 same=True，并提示是重新安装", r.status_code == 200 and d["same"] is True
                  and d["newer"] is False and any("相同" in w for w in d["warnings"]), str(d)[:160])
            r = client.post("/api/upgrade/prepare", headers=H, json={"id": d["id"]})
            check("prepare：同版本的包可以继续", r.status_code == 200, r.text[:120])
            launched.clear()
            r = client.post("/api/upgrade/apply", headers=H, json={"id": d["id"]})
            check("apply：同版本重新安装受理，前后版本相同", r.status_code == 200 and r.json().get("ok") is True
                  and launched[0][2]["from_version"] == launched[0][2]["to_version"] == CUR, r.text[:120])
            upgrade.maintenance.end()

            # 升级包签名设置
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            pub_pem = Ed25519PrivateKey.generate().public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
            r = client.get("/api/upgrade/security", headers=H)
            check("security：初始没有公钥、不强制", r.status_code == 200 and r.json()["configured"] is False
                  and r.json()["require_signature"] is False, r.text[:120])
            r = client.post("/api/upgrade/security", headers=H, json={"public_key": "not-a-pem", "require_signature": False})
            check("security：无效公钥 → 400", r.status_code == 400 and r.json()["code"] == "BAD_PUBLIC_KEY", r.text[:120])
            r = client.post("/api/upgrade/security", headers=H, json={"public_key": "", "require_signature": True})
            check("security：没有公钥不能开强制签名 → 400", r.status_code == 400 and r.json()["code"] == "KEY_REQUIRED", r.text[:120])
            n_sec = len(audit_rows("upgrade.security"))
            r = client.post("/api/upgrade/security", headers=H, json={"public_key": pub_pem, "require_signature": True})
            cfg_now = json.loads(settings.CONFIG_FILE.read_text(encoding="utf-8"))
            check("security：保存成功并写进 config.json", r.status_code == 200 and r.json()["require_signature"] is True
                  and cfg_now["upgrade_public_key"] == pub_pem.strip() and cfg_now["upgrade_require_signature"] is True, r.text[:160])
            check("security：改动记进操作审计（带来源地址）", len(audit_rows("upgrade.security")) == n_sec + 1
                  and audit_rows("upgrade.security")[-1] == ("admin", "admin", "", "testclient"), audit_rows("upgrade.security"))
            r = client.post("/api/upgrade/inspect", headers=H, files={"file": (
                "unsigned.zip", zip_tree(src, base / "api/unsigned.zip").read_bytes(), "application/zip")})
            check("强制签名：未签名的包被拒", r.status_code == 400 and r.json()["code"] == "SIGNATURE_REQUIRED", r.text[:120])
            sig_src = build_tree(base / "api/sigtree")
            sman = write_manifest(sig_src)
            sman["signature"] = {"alg": "ed25519", "key_id": "", "value": "broken"}
            (sig_src / "release.json").write_text(json.dumps(sman, ensure_ascii=False), encoding="utf-8")
            r = client.post("/api/upgrade/inspect", headers=H, files={"file": (
                "sig.zip", zip_tree(sig_src, base / "api/sig.zip").read_bytes(), "application/zip")})
            check("强制签名：签名值不对的包被拒", r.status_code == 400 and r.json()["code"] == "BAD_SIGNATURE", r.text[:120])
            r = client.post("/api/upgrade/security", headers=H, json={"public_key": "", "require_signature": False})
            check("security：清空公钥、关闭强制", r.json()["configured"] is False
                  and "upgrade_public_key" not in json.loads(settings.CONFIG_FILE.read_text(encoding="utf-8")))

            # MySQL 模式的升级前备份：本机没有 mysqldump，只有 JSON；导出逻辑用当前的 SQLite 引擎走一遍
            real_storage = dbmod.current_storage
            dbmod.current_storage = lambda: "mysql"
            try:
                name, note = upgrade._pre_backup(None, "9.9.9")
            finally:
                dbmod.current_storage = real_storage
            with zipfile.ZipFile(bkmod.BACKUP_DIR / name) as zf:
                names = set(zf.namelist())
                man = json.loads(zf.read("manifest.json").decode("utf-8"))
                dump = json.loads(zf.read("mysql-dump.json").decode("utf-8"))
            check("MySQL 模式：备份含配置、JSON 导出与清单", names == {"config.json", "mysql-dump.json", "manifest.json"}
                  and man["kind"] == "pre-upgrade" and man["database_kind"] == "mysql" and man["database_format"] == "json"
                  and dump["table_counts"].get("users", 0) >= 1 and dump["kind"] == "mysql-logical-backup",
                  (names, dump.get("table_counts")))
            check("MySQL 模式：说明里讲清不能在页面恢复", "不能在页面里恢复" in note, note)
            it = next(x for x in client.get("/api/backup/list", headers=H).json()["items"] if x["name"] == name)
            check("备份列表：MySQL 的升级前备份标成不能在页面恢复", it["kind"] == "pre-upgrade" and it["restorable"] is False
                  and it["mysql_sql"] is False and it["database_kind"] == "mysql", it)
            # 检查升级包是几秒钟的同步计算（解压、语法预检、逐文件校验）：检查进行中，别的请求必须照常得到响应
            real_inspect = upgrade.inspect_package
            upgrade.inspect_package = lambda *a, **k: (time.sleep(1.5), real_inspect(*a, **k))[1]
            outcome = []

            def _slow_upload():
                try:
                    rr = client.post("/api/upgrade/inspect", headers=H,
                                     files={"file": ("slow.zip", pkg, "application/zip")})
                    outcome.append((rr.status_code, rr.json().get("id")))
                except Exception as e:
                    outcome.append((0, repr(e)))

            try:
                th = threading.Thread(target=_slow_upload)
                th.start()
                time.sleep(0.4)
                t0 = time.time()
                r = client.get("/api/setup/status")
                cost = time.time() - t0
                th.join(40)
            finally:
                upgrade.inspect_package = real_inspect
            check("inspect：检查升级包期间服务照常响应别的请求（状态接口 %.2f 秒返回）" % cost,
                  len(outcome) == 1 and outcome[0][0] == 200 and r.status_code == 200 and cost < 1.0, (outcome, cost))
            if outcome and outcome[0][0] == 200:
                client.post("/api/upgrade/cancel", headers=H, json={"id": outcome[0][1]})
            check("info：暂存目录里没有残留的上传临时文件",
                  not list(upgrade.UPGRADE_DIR.glob("upload-*.zip")))
    finally:
        dbmod.dispose_engine()
        gc.collect()
        dbmod._state.update(engine=None, session_factory=None, ready=False)
        (dbmod.DATA_DIR, dbmod.SQLITE_FILE, bkmod.DB_FILE, bkmod.BACKUP_DIR,
         settings.CONFIG_FILE) = saved_db
        (upgrade.ROOT_DIR, upgrade.UPGRADE_DIR, upgrade.STATE_FILE, upgrade.LOG_FILE,
         upgrade.HELPER_SRC, upgrade.CONFIG_FILE, upgrade._launch_helper,
         upgrade._schedule_exit, upgrade.HISTORY_FILE) = saved_up


# ================================================================
# 端到端：真的把一份安装目录跑起来，再给它升级
# ============================================================
CREATE_NO_WINDOW = 0x08000000


def copy_install(src_root, dst):
    ignore = shutil.ignore_patterns("__pycache__", "data", "config.json", "backups", "logs",
                                    "*.log", "*.db", "test_*.py")
    for part in ("backend", "frontend", "tools"):
        shutil.copytree(src_root / part, dst / part, ignore=ignore)
    return dst


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http(method, path, port, body=None, token=None, data=None, headers=None, timeout=8):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, method=method)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if body is not None:
        req.data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        raw = r.read()
        return r.status, (json.loads(raw) if raw else None)


def get_status(port, timeout=4):
    try:
        return http("GET", "/api/setup/status", port, timeout=timeout)[1]
    except Exception:
        return None


def wait_up(port, timeout):
    end = time.time() + timeout
    while time.time() < end:
        st = get_status(port)
        if st:
            return st
        time.sleep(1)
    return None


def wait_down(port, timeout, token=None, sid=None):
    """等服务停下来。带着令牌和升级编号时，一旦状态已经是失败 / 已回退而服务还在，就不用干等了。"""
    end = time.time() + timeout
    while time.time() < end:
        if get_status(port) is None:
            return True
        if token and sid:
            try:
                st = http("GET", "/api/upgrade/status?id=%s" % sid, port, token=token, timeout=4)[1]["state"]
            except Exception:
                st = None
            if st and st.get("id") == sid and st.get("stage") in ("failed", "rolled_back"):
                return False
        time.sleep(0.5)
    return False


def build_package(install, base, version, notes, break_main=False):
    """用安装目录当前的程序文件造一个「更高版本」的升级包（整个目录压成 zip，最外层带目录名）。"""
    src = base / ("pkgsrc-" + version)
    copy_install(install, src)
    ver_py = src / "backend" / "app" / "version.py"
    text, n = re.subn(r'(APP_VERSION\s*=\s*")[^"]+(")', lambda m: m.group(1) + version + m.group(2),
                      ver_py.read_text(encoding="utf-8"))
    assert n == 1, "version.py 里没找到版本号"
    ver_py.write_text(text, encoding="utf-8")
    idx = src / "frontend" / "index.html"
    idx.write_text(re.sub(r"\?v=[\d.]+", "?v=" + version, idx.read_text(encoding="utf-8")), encoding="utf-8")
    if break_main:
        main_py = src / "backend" / "app" / "main.py"
        main_py.write_text(main_py.read_text(encoding="utf-8").replace(
            "# -*- coding: utf-8 -*-\n", "# -*- coding: utf-8 -*-\n"
            "raise RuntimeError('demo: broken package on purpose')\n", 1), encoding="utf-8")
    (src / "frontend" / ("pkg-%s.txt" % version)).write_text("marker " + version, encoding="utf-8")
    files = sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file())
    manifest = {"app": "nebula-ipam", "format": 1, "version": version,
                "built_at": "2099-12-18 12:00:00", "commit": "demo000", "notes": notes,
                "files": [{"path": f, "size": (src / f).stat().st_size, "sha256": sha256(src / f)}
                          for f in files]}
    (src / "release.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    zpath = base / ("pkg-%s.zip" % version)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("v%s/" % version, b"")
        for p in sorted(src.rglob("*")):
            if p.is_file():
                z.write(p, "v%s/%s" % (version, p.relative_to(src).as_posix()))
    shutil.rmtree(src, ignore_errors=True)
    return zpath


def upload(port, token, zpath):
    boundary = "----ipamupgtest" + os.urandom(6).hex()
    head = ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
            "Content-Type: application/zip\r\n\r\n" % (boundary, zpath.name)).encode("utf-8")
    body = head + zpath.read_bytes() + ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    return http("POST", "/api/upgrade/inspect", port, data=body, token=token,
                headers={"Content-Type": "multipart/form-data; boundary=" + boundary}, timeout=120)[1]


def wait_final(port, token, sid, timeout=60):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            st = http("GET", "/api/upgrade/status?id=%s" % sid, port, token=token, timeout=4)[1]["state"]
        except Exception:
            st = None
        if st and st.get("id") == sid and st.get("stage") in ("done", "rolled_back", "failed"):
            return st
        last = st or last
        time.sleep(1)
    return last


def run_cycle(port, token, zpath, label, notes=("演示升级说明一", "演示升级说明二"), manual=False):
    """走一遍完整流程，返回 (状态, 耗时秒)。"""
    t0 = time.time()
    if manual:
        r = http("POST", "/api/upgrade/rollback", port, token=token, timeout=30)[1]
        sid = r["id"]
        check("%s：回退受理，目标 %s" % (label, r.get("to_version")), r.get("ok") is True, str(r)[:120])
    else:
        d = upload(port, token, zpath)
        sid = d["id"]
        check("%s：上传后读出版本与升级说明" % label, d["version"] and (d["newer"] or d["same"]) is True
              and d["verified"] is True and d["notes"] == list(notes)
              and d["file_count"] > 5, str(d)[:200])
        d = http("POST", "/api/upgrade/prepare", port, body={"id": sid}, token=token, timeout=60)[1]
        check("%s：升级前自动备份" % label, (d.get("backup") or "").startswith("pre-upgrade-"), str(d)[:160])
        d = http("POST", "/api/upgrade/apply", port, body={"id": sid}, token=token, timeout=30)[1]
        check("%s：确认后开始升级" % label, d.get("ok") is True, str(d)[:120])
    down = wait_down(port, 120, token=token, sid=sid)
    check("%s：服务按时自行停止" % label, down)
    if not down:                   # 执行器没接手时服务照常运行，后面几步无从谈起
        raise RuntimeError("%s：服务没有按时停止" % label)
    st = wait_up(port, 240)
    check("%s：服务重新启动" % label, st is not None)
    state = wait_final(port, token, sid)
    check("%s：升级状态落定并记下了结果" % label, state and state.get("id") == sid, state)
    return state, time.time() - t0


def test_e2e(helper):
    print("[6] 端到端（真实子进程：上传 → 备份 → 确认 → 自动停服务、换文件、重启）")
    if not IS_WIN:
        print("  [跳过] 端到端只在 Windows 上运行")
        return
    base = tmpdir("ipam-upg-e2e-")
    install = base / "install"
    copy_install(SRC_ROOT, install)
    cfg_file = install / "backend" / "config.json"
    cfg_file.write_text(json.dumps({"storage": {"type": "sqlite"}, "storage_chosen": True,
                                    "scheduler": {"enabled": False, "collect_on_start": False}}),
                        encoding="utf-8")
    secret_before = json.loads(cfg_file.read_text(encoding="utf-8")).get("secret_key")
    port = free_port()
    env = dict(os.environ, IPAM_HOST="127.0.0.1", IPAM_PORT=str(port),
               PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    env.pop("IPAM_NO_CONSOLE", None)
    env.pop("IPAM_BIND_HOST", None)
    env.pop("IPAM_BIND_PORT", None)
    out = open(base / "first.out", "ab")
    proc = subprocess.Popen([sys.executable, "run.py"], cwd=str(install / "backend"), env=env,
                            stdout=out, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
    ver_py = install / "backend" / "app" / "version.py"
    ver_of = lambda path=ver_py: re.search(r'APP_VERSION\s*=\s*"([^"]+)"', path.read_text(encoding="utf-8")).group(1)
    log_file = install / "backend" / "logs" / "upgrade.log"
    uplog = lambda: log_file.read_text(encoding="utf-8") if log_file.is_file() else ""
    token = None
    try:
        st = wait_up(port, 90)
        check("端到端：测试实例启动", st is not None and st.get("version") == CUR, st)
        if not st:
            return
        _, r = http("POST", "/api/auth/login", port, body={"username": "admin", "password": "Admin@123"})
        t0 = r["token"]
        http("POST", "/api/auth/change-password", port, body={"old_password": "Admin@123", "new_password": E2E_PW}, token=t0)
        http("POST", "/api/setup/storage", port, body={"type": "sqlite"}, token=t0)
        token = http("POST", "/api/auth/login", port, body={"username": "admin", "password": E2E_PW})[1]["token"]
        http("POST", "/api/subnets", port, body={"name": "e2e-seg", "cidr": "172.16.250.0/24"}, token=token)
        subnets = lambda: [s["name"] for s in http("GET", "/api/subnets", port, token=token)[1]["items"]]
        check("端到端：造一条数据备用", subnets() == ["e2e-seg"], subnets())
        cfg_before = json.loads(cfg_file.read_text(encoding="utf-8"))
        secret_before = cfg_before.get("secret_key")

        # ---- ① 正常升级 ----
        pkg = build_package(install, base, "1.16.90", ["演示升级说明一", "演示升级说明二"])
        state, cost = run_cycle(port, token, pkg, "① 正常升级")
        st = get_status(port)
        check("① 跑起来的确实是新版本", st and st.get("version") == "1.16.90", st)
        check("① 状态：done，记了替换的文件数", state and state["stage"] == "done"
              and state["from_version"] == CUR and state["to_version"] == "1.16.90"
              and state.get("installed", 0) > 5 and state["rollback"] is False, state)
        check("① 程序文件已替换", ver_of() == "1.16.90"
              and (install / "frontend/pkg-1.16.90.txt").is_file()
              and 'APP_VERSION = "%s"' % CUR not in ver_py.read_text(encoding="utf-8"))
        check("① 配置文件（含密钥）原样保留", json.loads(cfg_file.read_text(encoding="utf-8")).get("secret_key") == secret_before
              and secret_before)
        check("① 数据保留：升级前登记的子网还在", subnets() == ["e2e-seg"], subnets())
        check("① 登录态保留：升级前的令牌仍然可用", http("GET", "/api/auth/me", port, token=token)[0] == 200)
        check("① 升级前备份在备份目录里", any((install / "backend/backups").glob("pre-upgrade-*.zip")))
        old_main = install / "backend/data/upgrade" / state["id"] / "old/backend/app/version.py"
        check("① 旧版本程序文件留底（回退用）", old_main.is_file() and 'APP_VERSION = "%s"' % CUR in old_main.read_text(encoding="utf-8"))
        check("① 旧进程是正常退出的（没有被强杀）", "强制结束" not in uplog(), uplog()[-300:])
        check("① 没有留下 .upg-tmp 临时文件", not list(install.rglob("*.upg-tmp")))
        check("① 新版本的访问日志没有写进执行器那边的 app.out",
              not (install / "backend/data/upgrade" / state["id"] / "app.out").is_file()
              or "GET /api" not in (install / "backend/data/upgrade" / state["id"] / "app.out").read_text(encoding="utf-8", errors="replace"))
        check("① 整个过程在 2 分钟内完成（实际 %.0f 秒）" % cost, cost < 120)
        d = http("GET", "/api/upgrade/info", port, token=token)[1]
        check("① info：提供回退到上一版本", d["rollback_to"] == CUR and d["in_progress"] is False, str(d)[:200])
        hist = http("GET", "/api/upgrade/history", port, token=token)[1]["items"]
        check("① 升级记录：执行器把结果写回记录", hist and hist[0]["id"] == state["id"] and hist[0]["stage"] == "done"
              and hist[0]["action"] == "upgrade" and hist[0]["by"] == "admin" and hist[0]["package"] == pkg.name
              and hist[0]["installed"] == state["installed"], str(hist)[:240])
        check("① 升级记录里的校验值就是上传包的 SHA-256", bool(hist) and hist[0]["sha256"] == sha256(pkg)
              and hist[0]["verified"] is True)
        check("① 说明文件（清单）不装进安装目录", not (install / "release.json").exists()
              and not (install / "版本信息.txt").exists())
        check("① 状态里记着新版本的数据库情况", (state.get("db") or {}).get("database_ready") is True
              and state.get("warnings") == [], state.get("db"))
        aud = http("GET", "/api/audit?action=upgrade.done", port, token=token)[1]
        check("① 升级结果记进了操作审计", aud["total"] >= 1 and aud["items"][0]["username"] == "admin"
              and aud["items"][0]["role"] == "admin", str(aud)[:160])
        costs = [cost]

        # ---- ② 手动回退 ----
        state, cost = run_cycle(port, token, None, "② 手动回退", manual=True)
        st = get_status(port)
        check("② 回到升级前的版本", st and st.get("version") == CUR, st)
        check("② 状态：done 且标记为回退", state and state["stage"] == "done" and state["rollback"] is True
              and state["to_version"] == CUR and state["from_version"] == "1.16.90", state)
        check("② 程序文件换回旧的，新带来的文件被移除", ver_of() == CUR
              and not (install / "frontend/pkg-1.16.90.txt").exists())
        check("② 数据与登录态仍然保留", subnets() == ["e2e-seg"]
              and http("GET", "/api/auth/me", port, token=token)[0] == 200)
        d = http("GET", "/api/upgrade/info", port, token=token)[1]
        check("② info：回退之后不再提供回退", d["rollback_to"] is None)
        hist = http("GET", "/api/upgrade/history", port, token=token)[1]["items"]
        check("② 升级记录：回退也记了一条", hist and hist[0]["id"] == state["id"] and hist[0]["action"] == "rollback"
              and hist[0]["stage"] == "done" and hist[0]["to_version"] == CUR, str(hist)[:200])
        check("② 旧进程同样是正常退出的", uplog().count("强制结束") == 0)
        costs.append(cost)

        # ---- ③ 新版本起不来：自动回滚 ----
        bad = build_package(install, base, "1.16.91", ["演示：这个包一启动就报错"], break_main=True)
        t0 = time.time()
        state, cost = run_cycle(port, token, bad, "③ 坏包", notes=["演示：这个包一启动就报错"])
        st = get_status(port)
        check("③ 自动回到能用的版本", st and st.get("version") == CUR, st)
        check("③ 状态：rolled_back，并带回真实的报错内容", state and state["stage"] == "rolled_back"
              and state["to_version"] == "1.16.91" and "broken package on purpose" in (state.get("error") or ""),
              state and {k: state.get(k) for k in ("stage", "error")})
        check("③ 程序文件换回能用的", ver_of() == CUR)
        check("③ 坏的版本没有被强杀等超时，发现得很快（实际 %.0f 秒）" % cost, cost < 60)
        check("③ 没有留下 .upg-tmp 临时文件", not list(install.rglob("*.upg-tmp")))
        d = http("GET", "/api/upgrade/info", port, token=token)[1]
        check("③ info：自动回滚后不提供再次回退", d["rollback_to"] is None and d["in_progress"] is False)
        hist = http("GET", "/api/upgrade/history", port, token=token)[1]["items"]
        check("③ 升级记录：坏包那次记为已回退", hist and hist[0]["id"] == state["id"] and hist[0]["stage"] == "rolled_back", str(hist)[:200])
        aud = http("GET", "/api/audit?action=upgrade.rolled_back", port, token=token)[1]
        check("③ 自动回退的结果记进了操作审计", aud["total"] >= 1, str(aud)[:160])

        # ---- ④ 同版本重新安装 ----
        same = build_package(install, base, CUR, ["演示：同版本重新安装"])
        state, cost = run_cycle(port, token, same, "④ 同版本重装", notes=["演示：同版本重新安装"])
        check("④ 重新安装后状态 done，前后版本相同", state and state["stage"] == "done"
              and state["from_version"] == CUR and state["to_version"] == CUR
              and (install / ("frontend/pkg-%s.txt" % CUR)).is_file(), state)
        costs.append(cost)
        check("③ 旧进程没有被强杀", uplog().count("强制结束") == 0, uplog()[-300:])
        check("③ 暂存目录没有无限堆积", len([p for p in (install / "backend/data/upgrade").iterdir() if p.is_dir()]) <= 3)
        costs.append(cost)
        print("     （正常升级 %.0f 秒、手动回退 %.0f 秒、坏包自动回滚 %.0f 秒、同版本重装 %.0f 秒）" % tuple(costs))
    except Exception:
        # 中途出错：把执行器那边的日志打出来再抛（状态、原因都在里面）
        print("  [中止] 端到端出错，现场保留在 %s" % base)
        print("  --- upgrade.log 末尾 ---\n" + uplog()[-2500:])
        for p in sorted((install / "backend/data/upgrade").glob("*/helper.out")):
            print("  --- %s/helper.out ---\n%s" % (p.parent.name,
                                                  p.read_text(encoding="utf-8", errors="replace")[-1500:]))
        raise
    finally:
        for pid in helper.listening_pids(port):
            if helper._is_python(pid):
                helper.kill_pid(pid)
        proc.poll() is None and proc.kill()
        out.close()
        token = None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    from app import upgrade as upgrade_mod

    spec = importlib.util.spec_from_file_location("upgrade_apply", str(SRC_ROOT / "tools" / "upgrade_apply.py"))
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)

    from app import settings

    base = tmpdir("ipam-upg-")
    saved = (upgrade_mod.ROOT_DIR, upgrade_mod.UPGRADE_DIR, upgrade_mod.STATE_FILE,
             upgrade_mod.LOG_FILE, upgrade_mod.HELPER_SRC, upgrade_mod.HISTORY_FILE,
             settings.CONFIG_FILE)
    try:
        test_versions(upgrade_mod)
        settings.CONFIG_FILE = base / "config.json"
        settings.CONFIG_FILE.write_text("{}", encoding="utf-8")
        install = build_tree(base / "install", upgrade_mod.APP_VERSION)
        upgrade_mod.ROOT_DIR = install
        upgrade_mod.HELPER_SRC = install / "tools" / "upgrade_apply.py"
        upgrade_mod.UPGRADE_DIR = base / "staging"
        upgrade_mod.STATE_FILE = upgrade_mod.UPGRADE_DIR / "state.json"
        upgrade_mod.HISTORY_FILE = upgrade_mod.UPGRADE_DIR / "history.json"
        test_inspect(upgrade_mod, base)
    finally:
        (upgrade_mod.ROOT_DIR, upgrade_mod.UPGRADE_DIR, upgrade_mod.STATE_FILE,
         upgrade_mod.LOG_FILE, upgrade_mod.HELPER_SRC, upgrade_mod.HISTORY_FILE,
         settings.CONFIG_FILE) = saved
    test_release_tool(upgrade_mod)
    test_helper(helper, tmpdir("ipam-upg-helper-"))
    test_api(upgrade_mod, tmpdir("ipam-upg-api-"))
    test_e2e(helper)

    print()
    failed = RESULTS.count(False)
    if failed:
        print("FAILED: %d 项" % failed)
        raise SystemExit(1)
    print("UPGRADE TESTS PASSED (%d 项)" % len(RESULTS))


if __name__ == "__main__":
    main()
