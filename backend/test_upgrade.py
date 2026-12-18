# -*- coding: utf-8 -*-
"""在线升级测试：升级包检查、执行器的文件与进程操作、接口，以及真实子进程的端到端。

运行：python test_upgrade.py（全程在临时目录内，不碰 config.json 与 data/ipam.db）

端到端用例把本安装目录的程序文件拷到临时目录、真的跑起来（127.0.0.1 临时端口），
再上传一个「更高版本」的升级包，验证服务自己停掉、换文件、以新版本重新启动；
以及手动回退到上一版本、新版本起不来时自动回滚。
设备名、地址、口令全是虚构样例。
"""
import atexit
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


def write_manifest(root, version="9.9.9", notes=None, skip=()):
    files = sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                   if p.is_file() and p.name != "release.json" and p.relative_to(root).as_posix() not in skip)
    manifest = {"app": "nebula-ipam", "format": 1, "version": version,
                "built_at": "2099-01-02 10:00:00", "commit": "demo000",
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
    notes = upgrade.release_notes(SAMPLE_README, "9.9.9")
    check("升级说明：取出该版本的各条要点", notes == ["新增「演示功能」：上传演示包，自动备份并替换文件", "修复 某处 的 问题"], notes)
    check("升级说明：不会串到下一个版本", all("演示页" not in n for n in notes))
    check("升级说明：版本不存在返回空", upgrade.release_notes(SAMPLE_README, "1.0.0") == [])
    check("升级说明：没有「更新记录」返回空", upgrade.release_notes("# Demo\n", "9.9.9") == [])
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

    rec = upgrade.inspect_package(z)
    check("标准发布包：读出版本号", rec["version"] == "9.9.9" and rec["source"] == "manifest", rec["version"])
    check("标准发布包：升级说明来自清单", rec["notes"] == ["演示升级说明一", "演示升级说明二"])
    check("标准发布包：按清单逐个文件校验", rec["verified"] is True)
    check("标准发布包：文件清单", "backend/app/main.py" in rec["files"] and "release.json" in rec["files"]
          and "start.bat" in rec["files"] and rec["file_count"] == len(rec["files"]))
    check("标准发布包：解压到了暂存目录", (upgrade.UPGRADE_DIR / rec["id"] / "new" / "backend" / "run.py").is_file())
    check("标准发布包：built_at / commit", rec["built_at"] == "2099-01-02 10:00:00" and rec["commit"] == "demo000")
    check("标准发布包：还没备份", rec["prepared"] is False and rec["backup"] is None)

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
          and rec["notes"][0].startswith("新增「演示功能」"), (rec["version"], rec["notes"]))
    check("旧式发布包：built_at 取自「生成时间」", rec["built_at"] == "2099-01-02 10:00:00", rec["built_at"])
    (base / "old.zip").unlink()

    # 更旧：只有 main.py 里的版本号
    bare = build_tree(base / "baretree", "8.8.8")
    rec = upgrade.inspect_package(zip_tree(bare, base / "bare.zip", drop=("README.md",)).read_bytes())
    check("没有任何版本文件：从 main.py 认版本号", rec["version"] == "8.8.8" and rec["source"] == "main", rec["version"])
    (base / "bare.zip").unlink()
    nosrc = build_tree(base / "nosrctree", "8.8.8")
    (nosrc / "backend/app/main.py").write_text("# no version here\n", encoding="utf-8")
    e = err_of(upgrade.inspect_package, zip_tree(nosrc, base / "nov.zip", drop=("README.md",)).read_bytes())
    check("认不出版本号 → 拒收", e == (400, "BAD_PACKAGE"), e)
    (base / "nov.zip").unlink()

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
    check("执行器：参数不全 / 计划文件读不了 → 退出码 2，不做任何事",
          helper.main(["x"]) == 2 and helper.main(["x", str(base / "nope-plan.json")]) == 2)


# ================================================================
def test_release_tool(upgrade):
    """tools/make_release.py：发布副本收哪些文件、「升级说明」怎么提取（与本模块里的同名函数一致）。"""
    print("[3] 发布清单的生成")
    spec = importlib.util.spec_from_file_location("make_release", str(SRC_ROOT / "tools" / "make_release.py"))
    mr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mr)
    saved = mr.ROOT
    try:
        mr.ROOT = build_tree(tmpdir("ipam-upg-rel-"), "1.15.9")
        (mr.ROOT / "release.json").write_text('{"stale": true}', encoding="utf-8")
        (mr.ROOT / "版本信息.txt").write_text("stale", encoding="utf-8")
        (mr.ROOT / "backend" / "config.json").write_text('{"secret_key": "HACK"}', encoding="utf-8")
        (mr.ROOT / "backend" / "data").mkdir()
        (mr.ROOT / "backend" / "data" / "ipam.db").write_bytes(b"db")
        (mr.ROOT / "backend" / "app" / "__pycache__").mkdir()
        (mr.ROOT / "backend" / "app" / "__pycache__" / "m.pyc").write_bytes(b"x")
        files, _skipped = mr.collect()
        names = [p.as_posix() for p in files]
        check("发布副本不带运行数据、密钥与字节码", "backend/config.json" not in names
              and not any(n.startswith(("backend/data/", "backend/app/__pycache__/")) for n in names), names)
        check("发布副本不带上次生成的清单文件", "release.json" not in names and "版本信息.txt" not in names, names)
        check("发布副本带上了升级执行器", "tools/upgrade_apply.py" in names)
        readme = SAMPLE_README.replace("9.9.9", "1.15.9").replace("9.9.8", "1.15.8")
        (mr.ROOT / "README.md").write_text(readme, encoding="utf-8")
        notes = mr.release_notes(readme, "1.15.9")
        check("make_release 与 upgrade.release_notes 提取结果一致", notes == upgrade.release_notes(readme, "1.15.9")
              and notes and "新增「演示功能」" in notes[0], notes)
        write_manifest(mr.ROOT, "1.15.9", notes)
        staged = sorted(p.relative_to(mr.ROOT).as_posix() for p in mr.ROOT.rglob("*")
                        if p.is_file() and p.name != "release.json")
        check("这样生成的清单能被升级包校验接受",
              upgrade._verify_manifest(mr.ROOT, json.loads((mr.ROOT / "release.json").read_text(encoding="utf-8")), staged) is True)
    finally:
        mr.ROOT = saved


# ================================================================
def test_api(upgrade, base):
    print("[5] 接口（不上传真进程）")
    from fastapi.testclient import TestClient
    from app import db as dbmod
    from app import backup as bkmod
    from app import settings
    from app.main import app

    saved_db = (dbmod.DATA_DIR, dbmod.SQLITE_FILE, bkmod.DB_FILE, bkmod.BACKUP_DIR,
                settings.CONFIG_FILE)
    saved_up = (upgrade.ROOT_DIR, upgrade.UPGRADE_DIR, upgrade.STATE_FILE, upgrade.LOG_FILE,
                upgrade.HELPER_SRC, upgrade.CONFIG_FILE, upgrade._launch_helper,
                upgrade._schedule_exit)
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
        build_tree(upgrade.ROOT_DIR, "1.15.2")
        upgrade.UPGRADE_DIR = dbmod.DATA_DIR / "upgrade"
        upgrade.STATE_FILE = upgrade.UPGRADE_DIR / "state.json"
        upgrade.LOG_FILE = base / "api/logs/upgrade.log"
        upgrade.HELPER_SRC = upgrade.ROOT_DIR / "tools" / "upgrade_apply.py"
        upgrade.CONFIG_FILE = settings.CONFIG_FILE

        def fake_launch(helper, work, plan):
            launched.append((Path(helper), Path(work), plan))

        upgrade._launch_helper = fake_launch
        upgrade._schedule_exit = lambda sid, delay=1.5: launched.append(sid)

        with TestClient(app) as client:
            r = client.get("/api/setup/status")
            check("setup/status 带上版本号", r.json().get("version") == app.version == "1.15.2", r.json().get("version"))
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
                  and d["current_version"] == "1.15.2", d)
            check("info：还没有升级记录", d["last"] is None and d["in_progress"] is False and d["rollback_to"] is None)

            src = build_tree(base / "api/tree")
            write_manifest(src)
            pkg = zip_tree(src, base / "api/pkg.zip").read_bytes()
            r = client.post("/api/upgrade/inspect", headers=H,
                            files={"file": ("pkg.zip", pkg, "application/zip")})
            d = r.json()
            check("inspect：返回版本、说明、校验结果", r.status_code == 200 and d["version"] == "9.9.9"
                  and d["newer"] is True and d["verified"] is True and d["notes"] == ["演示升级说明一", "演示升级说明二"]
                  and d["current_version"] == "1.15.2" and d["file_count"] > 0, str(d)[:200])
            check("inspect：不把整份文件清单回给页面", "files" not in d)
            sid = d["id"]
            r = client.post("/api/upgrade/apply", headers=H, json={"id": sid})
            check("没做升级前备份就直接升级 → 400", r.status_code == 400 and r.json()["code"] == "NOT_PREPARED")
            r = client.post("/api/upgrade/prepare", headers=H, json={"id": sid})
            d = r.json()
            check("prepare：生成升级前备份", r.status_code == 200 and (d["backup"] or "").startswith("pre-upgrade-"), str(d)[:160])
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
            check("apply：拉起执行器（用副本）", len(launched) == 2 and launched[1] == sid
                  and launched[0][0].name == "helper.py" and launched[0][0].is_file()
                  and (launched[0][1] / "plan.json").is_file(), launched[1:])
            check("apply：执行器一接手（状态离开 launching）才允许停服务",
                  upgrade._wait_helper(sid, 0.3) is False and upgrade.read_state()["stage"] == "launching")
            upgrade.write_state(stage="waiting")
            check("apply：执行器回执 waiting 后放行", upgrade._wait_helper(sid, 2) is True)
            plan = launched[0][2]
            check("plan：安装目录、监听地址、文件清单", plan["install_dir"] == str(upgrade.ROOT_DIR)
                  and plan["host"] == upgrade.bind_host() and plan["port"] == upgrade.bind_port()
                  and "backend/app/main.py" in plan["files"] and plan["app_pid"] == os.getpid()
                  and plan["from_version"] == "1.15.2" and plan["to_version"] == "9.9.9"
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
            check("status：带当前版本与状态", d["current_version"] == "1.15.2" and d["state"]["id"] == sid)
            r = client.post("/api/upgrade/rollback", headers=H)
            check("没有升级成功的记录时不能回退 → 400", r.status_code == 400 and r.json()["code"] == "NO_ROLLBACK")

            # 模拟执行器跑完：状态 done，留有 old/
            old_dir = upgrade.UPGRADE_DIR / sid / "old" / "backend" / "app"
            old_dir.mkdir(parents=True)
            (old_dir / "main.py").write_text("old", encoding="utf-8")
            upgrade.write_state(stage="done", from_version="1.15.2", to_version="9.9.9", installed=5,
                                added=["frontend/new.js"])
            d = client.get("/api/upgrade/info", headers=H).json()
            check("info：升级成功后提供回退到上一版本", d["in_progress"] is False and d["rollback_to"] == "1.15.2"
                  and d["last"]["stage"] == "done" and d["last"]["old_dir"])
            launched.clear()
            r = client.post("/api/upgrade/rollback", headers=H)
            check("rollback：受理", r.status_code == 200 and r.json().get("ok") and r.json().get("to_version") == "1.15.2", r.text[:120])
            plan = launched[0][2]
            check("rollback：用上次的 old/ 当来源、目标版本是升级前的版本", plan["rollback"] is True
                  and plan["new_dir"] == str(upgrade.UPGRADE_DIR / sid / "old")
                  and plan["files"] == ["backend/app/main.py"] and plan["to_version"] == "1.15.2"
                  and plan["remove"] == ["frontend/new.js"]
                  and plan["backup"] and plan["id"] != sid, str(plan)[:200])
            upgrade.write_state(id=plan["id"], stage="done", rollback=True, from_version="9.9.9", to_version="1.15.2")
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
            check("inspect：旧版本包 newer=False", r.status_code == 200 and d["newer"] is False, str(d)[:120])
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
         upgrade._schedule_exit) = saved_up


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


def wait_down(port, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if get_status(port) is None:
            return True
        time.sleep(0.5)
    return False


def build_package(install, base, version, notes, break_main=False):
    """用安装目录当前的程序文件造一个「更高版本」的升级包（整个目录压成 zip，最外层带目录名）。"""
    src = base / ("pkgsrc-" + version)
    copy_install(install, src)
    main_py = src / "backend" / "app" / "main.py"
    text, n = re.subn(r'(app = FastAPI\(title="Nebula IPAM", version=")[^"]+(")',
                      lambda m: m.group(1) + version + m.group(2), main_py.read_text(encoding="utf-8"))
    assert n == 1, "main.py 里没找到版本号"
    if break_main:
        text = text.replace("# -*- coding: utf-8 -*-\n", "# -*- coding: utf-8 -*-\n"
                            "raise RuntimeError('demo: broken package on purpose')\n", 1)
    main_py.write_text(text, encoding="utf-8")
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
        check("%s：上传后读出版本与升级说明" % label, d["version"] and d["newer"] is True
              and d["verified"] is True and d["notes"] == list(notes)
              and d["file_count"] > 5, str(d)[:200])
        d = http("POST", "/api/upgrade/prepare", port, body={"id": sid}, token=token, timeout=60)[1]
        check("%s：升级前自动备份" % label, (d.get("backup") or "").startswith("pre-upgrade-"), str(d)[:160])
        d = http("POST", "/api/upgrade/apply", port, body={"id": sid}, token=token, timeout=30)[1]
        check("%s：确认后开始升级" % label, d.get("ok") is True, str(d)[:120])
    check("%s：服务按时自行停止" % label, wait_down(port, 120))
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
    main_py = install / "backend" / "app" / "main.py"
    log_file = install / "backend" / "logs" / "upgrade.log"
    uplog = lambda: log_file.read_text(encoding="utf-8") if log_file.is_file() else ""
    token = None
    try:
        st = wait_up(port, 90)
        check("端到端：测试实例启动", st is not None and st.get("version") == "1.15.2", st)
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
        pkg = build_package(install, base, "1.15.90", ["演示升级说明一", "演示升级说明二"])
        state, cost = run_cycle(port, token, pkg, "① 正常升级")
        st = get_status(port)
        check("① 跑起来的确实是新版本", st and st.get("version") == "1.15.90", st)
        check("① 状态：done，记了替换的文件数", state and state["stage"] == "done"
              and state["from_version"] == "1.15.2" and state["to_version"] == "1.15.90"
              and state.get("installed", 0) > 5 and state["rollback"] is False, state)
        check("① 程序文件已替换", 'version="1.15.90"' in main_py.read_text(encoding="utf-8")
              and (install / "frontend/pkg-1.15.90.txt").is_file())
        check("① 配置文件（含密钥）原样保留", json.loads(cfg_file.read_text(encoding="utf-8")).get("secret_key") == secret_before
              and secret_before)
        check("① 数据保留：升级前登记的子网还在", subnets() == ["e2e-seg"], subnets())
        check("① 登录态保留：升级前的令牌仍然可用", http("GET", "/api/auth/me", port, token=token)[0] == 200)
        check("① 升级前备份在备份目录里", any((install / "backend/backups").glob("pre-upgrade-*.zip")))
        old_main = install / "backend/data/upgrade" / state["id"] / "old/backend/app/main.py"
        check("① 旧版本程序文件留底（回退用）", old_main.is_file() and 'version="1.15.2"' in old_main.read_text(encoding="utf-8"))
        check("① 旧进程是正常退出的（没有被强杀）", "强制结束" not in uplog(), uplog()[-300:])
        check("① 没有留下 .upg-tmp 临时文件", not list(install.rglob("*.upg-tmp")))
        check("① 新版本的访问日志没有写进执行器那边的 app.out",
              not (install / "backend/data/upgrade" / state["id"] / "app.out").is_file()
              or "GET /api" not in (install / "backend/data/upgrade" / state["id"] / "app.out").read_text(encoding="utf-8", errors="replace"))
        check("① 整个过程在 2 分钟内完成（实际 %.0f 秒）" % cost, cost < 120)
        d = http("GET", "/api/upgrade/info", port, token=token)[1]
        check("① info：提供回退到 v1.15.2", d["rollback_to"] == "1.15.2" and d["in_progress"] is False, str(d)[:200])
        costs = [cost]

        # ---- ② 手动回退 ----
        state, cost = run_cycle(port, token, None, "② 手动回退", manual=True)
        st = get_status(port)
        check("② 回到升级前的版本", st and st.get("version") == "1.15.2", st)
        check("② 状态：done 且标记为回退", state and state["stage"] == "done" and state["rollback"] is True
              and state["to_version"] == "1.15.2" and state["from_version"] == "1.15.90", state)
        check("② 程序文件换回旧的，新带来的文件被移除", 'version="1.15.2"' in main_py.read_text(encoding="utf-8")
              and not (install / "frontend/pkg-1.15.90.txt").exists())
        check("② 数据与登录态仍然保留", subnets() == ["e2e-seg"]
              and http("GET", "/api/auth/me", port, token=token)[0] == 200)
        d = http("GET", "/api/upgrade/info", port, token=token)[1]
        check("② info：回退之后不再提供回退", d["rollback_to"] is None)
        check("② 旧进程同样是正常退出的", uplog().count("强制结束") == 0)
        costs.append(cost)

        # ---- ③ 新版本起不来：自动回滚 ----
        bad = build_package(install, base, "1.15.91", ["演示：这个包一启动就报错"], break_main=True)
        t0 = time.time()
        state, cost = run_cycle(port, token, bad, "③ 坏包", notes=["演示：这个包一启动就报错"])
        st = get_status(port)
        check("③ 自动回到能用的版本", st and st.get("version") == "1.15.2", st)
        check("③ 状态：rolled_back，并带回真实的报错内容", state and state["stage"] == "rolled_back"
              and state["to_version"] == "1.15.91" and "broken package on purpose" in (state.get("error") or ""),
              state and {k: state.get(k) for k in ("stage", "error")})
        check("③ 程序文件换回能用的", 'version="1.15.2"' in main_py.read_text(encoding="utf-8"))
        check("③ 坏的版本没有被强杀等超时，发现得很快（实际 %.0f 秒）" % cost, cost < 60)
        check("③ 没有留下 .upg-tmp 临时文件", not list(install.rglob("*.upg-tmp")))
        d = http("GET", "/api/upgrade/info", port, token=token)[1]
        check("③ info：自动回滚后不提供再次回退", d["rollback_to"] is None and d["in_progress"] is False)
        check("③ 旧进程没有被强杀", uplog().count("强制结束") == 0, uplog()[-300:])
        check("③ 暂存目录没有无限堆积", len([p for p in (install / "backend/data/upgrade").iterdir() if p.is_dir()]) <= 3)
        costs.append(cost)
        print("     （正常升级 %.0f 秒、手动回退 %.0f 秒、坏包自动回滚 %.0f 秒）" % tuple(costs))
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

    base = tmpdir("ipam-upg-")
    saved = (upgrade_mod.ROOT_DIR, upgrade_mod.UPGRADE_DIR, upgrade_mod.STATE_FILE,
             upgrade_mod.LOG_FILE, upgrade_mod.HELPER_SRC)
    try:
        test_versions(upgrade_mod)
        install = build_tree(base / "install", "1.15.2")
        upgrade_mod.ROOT_DIR = install
        upgrade_mod.HELPER_SRC = install / "tools" / "upgrade_apply.py"
        upgrade_mod.UPGRADE_DIR = base / "staging"
        upgrade_mod.STATE_FILE = upgrade_mod.UPGRADE_DIR / "state.json"
        test_inspect(upgrade_mod, base)
    finally:
        (upgrade_mod.ROOT_DIR, upgrade_mod.UPGRADE_DIR, upgrade_mod.STATE_FILE,
         upgrade_mod.LOG_FILE, upgrade_mod.HELPER_SRC) = saved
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
