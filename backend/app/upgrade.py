# -*- coding: utf-8 -*-
"""在线升级（应用内部分）：检查升级包 → 升级前备份 → 交给独立执行器替换文件并重启。

用户视角的流程：
  1. 上传升级包（用 release.bat 生成的版本目录压缩成的 zip）
  2. 页面显示包里的版本号和升级说明，用户确认继续
  3. 自动留一份升级前备份（「备份与恢复」列表里能看到、能恢复）
  4. 用户再次确认 → IPAM 把执行器 tools/upgrade_apply.py 拉起来，然后自己正常退出；
     之后由执行器完成：换程序文件 → 重新启动 → 新版本起不来就换回旧文件

数据库、配置、备份、日志都在 backend/data、backend/config.json、backend/backups、
backend/logs 里，换文件时一律不动，所以升级不需要导出再导入数据。

目录约定（都在 backend/data/upgrade/ 下，不进发布包、不入库）：
  <id>/new/        解压出来的升级包
  <id>/old/        被替换掉的旧程序文件（回退用）
  <id>/plan.json   交给执行器的全部信息
  state.json       最近一次升级的阶段与结果
"""
import asyncio
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import db as dbmod
from .errors import ApiError
from .settings import CONFIG_FILE

IS_WIN = sys.platform == "win32"

APP_DIR = Path(__file__).resolve().parent.parent      # backend/
ROOT_DIR = APP_DIR.parent                             # 安装目录（backend 的上一级）
UPGRADE_DIR = dbmod.DATA_DIR / "upgrade"
STATE_FILE = UPGRADE_DIR / "state.json"
LOG_FILE = APP_DIR / "logs" / "upgrade.log"
HELPER_SRC = ROOT_DIR / "tools" / "upgrade_apply.py"

MANIFEST = "release.json"          # 发布目录里的清单（tools/make_release.py 生成）
MAX_ZIP = 400 * 1024 * 1024
MAX_TOTAL = 2 * 1024 * 1024 * 1024
MAX_FILES = 20000
REQUIRED = ("backend/run.py", "backend/app/main.py", "backend/requirements.txt",
            "frontend/index.html")
# 运行数据与密钥：升级包里带着也不装（可能是有人把正在运行的目录直接压缩了）
PRESERVED = (".git", "backend/config.json", "backend/data", "backend/backups", "backend/logs")
# 可执行 / 脚本类文件不允许出现在升级包里（根目录的三个启动脚本除外）
_BAD_EXT = {".exe", ".dll", ".pyd", ".msi", ".msp", ".scr", ".com", ".pif", ".vbs", ".vbe",
            ".jse", ".wsf", ".wsh", ".hta", ".ps1", ".psm1", ".psd1", ".cmd", ".bat", ".msc",
            ".cpl", ".reg", ".lnk", ".sys", ".drv", ".ocx", ".jar"}
_ROOT_BATS = {"start.bat", "stop.bat", "release.bat"}
_JUNK = {"thumbs.db", "desktop.ini", ".ds_store"}
FINAL = ("done", "rolled_back", "failed")

_lock = threading.Lock()
_VER = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?\s*([-+][\w.\-+]*)?")
_BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
_DEVICE = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} \
    | {"LPT%d" % i for i in range(1, 10)}
_SID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")


# ---------------------------------------------------------------- 版本号
def parse_version(text):
    """'1.15.2' → (1, 15, 2, 1)；'1.16.0-alpha' → (1, 16, 0, 0)：带预发布标记的排在同号正式版之前。"""
    m = _VER.search(str(text or ""))
    if not m:
        return None
    tag = (m.group(4) or "").lstrip("-+").lower()
    pre = 1
    if re.match(r"^(alpha|beta|rc|pre|preview|dev|a|b|c)[.\d]*$", tag):
        pre = 0
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0), pre)


def current_version():
    from .main import app
    return app.version


def release_notes(text, version):
    """从 README「更新记录」里取出某个版本的各条要点（去掉 markdown 标记）。
    与 tools/make_release.py 里的同名函数保持一致。"""
    lines = str(text or "").replace("\r\n", "\n").split("\n")
    try:
        start = next(i for i, l in enumerate(lines) if l.strip() == "## 更新记录")
    except StopIteration:
        return []
    head = "- **v%s" % version
    i = next((k for k in range(start, len(lines)) if lines[k].startswith(head)), None)
    if i is None:
        return []
    out = []
    for line in lines[i + 1:]:
        if line.startswith("- **v") or line.startswith("## "):
            break
        s = line.strip()
        if s.startswith("- "):
            out.append(s[2:])
        elif s and out:
            out[-1] = out[-1].rstrip() + s       # 中文续行直接拼接
    clean = lambda s: re.sub(r"`([^`]*)`", r"\1", s.replace("**", "")).strip()
    return [clean(s) for s in out if clean(s)]


# ---------------------------------------------------------------- 升级包
def _zip_name(info):
    """zip 里的文件名：带 UTF-8 标志的直接用；Windows 资源管理器压缩的不带标志、
    按本机代码页存，要还原一下，否则「版本信息.txt」这类中文名会变成乱码。"""
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("mbcs")
        except Exception:
            pass
    return name.replace("\\", "/")


def safe_rel(name):
    """zip 条目名 → 安装目录下的相对路径（posix 写法）；不安全返回 None。"""
    n = str(name).replace("\\", "/").strip()
    if not n or n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        return None
    parts = [p for p in n.split("/") if p not in ("", ".")]
    for p in parts:
        if p == ".." or _BAD_CHARS.search(p) or p != p.rstrip(" ."):
            return None
        if p.split(".")[0].upper() in _DEVICE:
            return None
    return "/".join(parts) if parts else None


def is_preserved(rel):
    r = str(rel).lower()
    if r.split("/", 1)[0] == ".git":
        return True
    for p in PRESERVED[1:]:
        if r == p or r.startswith(p + "/"):
            return True
    return False


def _dangerous(rel):
    if rel.lower() in _ROOT_BATS:
        return False
    name = rel.rsplit("/", 1)[-1]
    return "." in name and ("." + name.rsplit(".", 1)[-1].lower()) in _BAD_EXT


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _stage(src, dest):
    """把升级包解压到 dest。返回 (相对路径列表, 被忽略的运行数据列表)。
    包里只要有 一个 不安全的条目，整个包就拒收。"""
    try:
        zf = zipfile.ZipFile(src if isinstance(src, (str, Path)) else io.BytesIO(src))
    except Exception:
        raise ApiError(400, "BAD_ZIP", "无法解析升级包（不是有效的 zip 文件）")
    staged, skipped, total = [], [], 0
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES:
            raise ApiError(400, "TOO_LARGE", "升级包里的文件太多（超过 %d 个）" % MAX_FILES)
        names = [_zip_name(i) for i in infos]
        # 整个版本目录被压缩时，最外层是目录名（如 v1.15.2/），要去掉
        tops = {n.split("/", 1)[0] for n in names if n and not n.startswith("__MACOSX/")}
        root = ""
        if len(tops) == 1:
            cand = next(iter(tops)) + "/"
            if (cand + "backend/run.py") in names:
                root = cand
        for info, name in zip(infos, names):
            if not name or name.startswith("__MACOSX/") or name.endswith("/"):
                continue
            rel_name = name[len(root):] if root and name.startswith(root) else name
            rel = safe_rel(rel_name)
            if rel is None:
                raise ApiError(400, "BAD_ZIP_ENTRY", "升级包里有不安全的路径：%s" % name)
            if rel.rsplit("/", 1)[-1].lower() in _JUNK or "__pycache__" in rel.split("/") \
                    or rel.endswith((".pyc", ".pyo")):
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ApiError(400, "BAD_ZIP_ENTRY", "升级包里不能有符号链接：%s" % rel)
            if info.flag_bits & 0x1:
                raise ApiError(400, "BAD_ZIP_ENTRY", "升级包不能加密：%s" % rel)
            if is_preserved(rel):
                skipped.append(rel)
                continue
            if _dangerous(rel):
                raise ApiError(400, "BAD_ZIP_ENTRY", "升级包里有不允许的文件类型：%s" % rel)
            total += info.file_size
            if total > MAX_TOTAL:
                raise ApiError(400, "TOO_LARGE", "升级包解压后超过 2GB")
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as s, open(target, "wb") as out:
                shutil.copyfileobj(s, out)
            staged.append(rel)
    return sorted(staged), sorted(skipped)


def read_release_info(new_dir):
    """从解压后的升级包里读版本号与升级说明。
    优先级：release.json 清单 → 《版本信息.txt》（升级说明取包内 README）→ main.py。"""
    mf = Path(new_dir) / MANIFEST
    if mf.is_file():
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if isinstance(data, dict) and data.get("app") == "nebula-ipam" and data.get("version"):
            return {"version": str(data["version"]), "built_at": str(data.get("built_at") or ""),
                    "commit": str(data.get("commit") or ""),
                    "notes": [str(x) for x in (data.get("notes") or []) if str(x).strip()],
                    "source": "manifest", "manifest": data}
    version, built = "", ""
    txt = Path(new_dir) / "版本信息.txt"
    if txt.is_file():
        raw = txt.read_bytes()
        for enc in ("utf-8-sig", "gbk"):
            try:
                lines = raw.decode(enc).splitlines()
                break
            except UnicodeDecodeError:
                lines = []
        m = re.search(r"Nebula IPAM\s+v([\w.\-]+)", lines[0] if lines else "")
        if m:
            version = m.group(1)
            m2 = re.search(r"生成时间[：:]\s*([\d\-: ]+)", "\n".join(lines))
            built = m2.group(1).strip() if m2 else ""
    source = "readme"
    if not version:
        main_py = Path(new_dir) / "backend" / "app" / "main.py"
        m = re.search(r'version\s*=\s*"([\w.\-]+)"',
                      main_py.read_text(encoding="utf-8")) if main_py.is_file() else None
        if m:
            version, source = m.group(1), "main"
    if not version:
        raise ApiError(400, "BAD_PACKAGE", "认不出升级包的版本号：请上传用 release.bat 生成的版本目录压缩成的 zip")
    readme = Path(new_dir) / "README.md"
    notes = release_notes(readme.read_text(encoding="utf-8"), version) if readme.is_file() else []
    return {"version": version, "built_at": built, "commit": "", "notes": notes,
            "source": source, "manifest": None}


def _verify_manifest(new_dir, manifest, staged):
    """发布清单里有每个文件的 SHA-256：核对升级包是否完整、有没有被改动过。"""
    entries = manifest.get("files")
    if not isinstance(entries, list):
        return False
    expected = {}
    for e in entries:
        # 清单自己不参与校验：它装不下自己的校验值
        if isinstance(e, dict) and e.get("path") and e["path"] != MANIFEST:
            expected[str(e["path"])] = str(e.get("sha256") or "")
    missing = sorted(p for p in expected if p not in staged)
    if missing:
        raise ApiError(400, "BAD_PACKAGE",
                       "升级包不完整：缺少 %d 个文件（如 %s）。请把整个版本目录压缩后再上传"
                       % (len(missing), ", ".join(missing[:3])))
    bad = [p for p, digest in expected.items() if digest and _sha256(Path(new_dir) / p) != digest]
    if bad:
        raise ApiError(400, "BAD_PACKAGE",
                       "有 %d 个文件与发布清单对不上（如 %s），升级包可能损坏或被改动过"
                       % (len(bad), ", ".join(bad[:3])))
    return True


def _writable(directory):
    probe = Path(directory) / ".upgrade-write-test"
    try:
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def support():
    """(是否支持在线升级, 不支持的原因)"""
    if not IS_WIN:
        return False, "在线升级目前只支持 Windows 部署"
    if not HELPER_SRC.is_file():
        return False, "安装目录里缺少 tools/upgrade_apply.py，无法在线升级"
    if not (ROOT_DIR / "backend" / "run.py").is_file():
        return False, "安装目录结构不对（找不到 backend/run.py），无法在线升级"
    if not _writable(ROOT_DIR):
        return False, "安装目录不可写（请用有写入权限的账号运行 IPAM）"
    return True, ""


def inspect_package(src):
    """检查升级包并解压到 backend/data/upgrade/<id>/new/。返回这次暂存的记录。"""
    ok, reason = support()
    if not ok:
        raise ApiError(400, "UPGRADE_UNSUPPORTED", reason)
    UPGRADE_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        return _inspect_locked(src)


def _inspect_locked(src):
    sid = "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3))
    work = UPGRADE_DIR / sid
    new_dir = work / "new"
    try:
        new_dir.mkdir(parents=True)
        staged, skipped = _stage(src, new_dir)
        need = [p for p in REQUIRED if p not in staged]
        if need:
            raise ApiError(400, "BAD_PACKAGE",
                           "这不是 Nebula IPAM 的发布包：缺少 %s。请把 release.bat 生成的整个版本目录压缩成 zip 再上传"
                           % "、".join(need))
        info = read_release_info(new_dir)
        verified = _verify_manifest(new_dir, info["manifest"], staged) if info["manifest"] else False
        record = {
            "id": sid, "version": info["version"], "built_at": info["built_at"],
            "commit": info["commit"], "notes": info["notes"], "source": info["source"],
            "verified": verified, "files": staged, "file_count": len(staged),
            "total_size": sum((new_dir / p).stat().st_size for p in staged),
            "skipped": skipped, "staged_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "prepared": False, "backup": None,
        }
        (work / "info.json").write_text(json.dumps(record, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise
    _prune_staging(sid)
    return record


def _prune_staging(keep):
    """暂存目录只留两份：正在处理的这次、最近一次升级的那份（里面的 old/ 用来回退）。"""
    keep_dirs = {keep}
    st = read_state() or {}
    if st.get("id"):
        keep_dirs.add(st["id"])
    if UPGRADE_DIR.is_dir():
        for d in UPGRADE_DIR.iterdir():
            if d.is_dir() and d.name not in keep_dirs:
                shutil.rmtree(d, ignore_errors=True)


def _load_staging(sid):
    if not isinstance(sid, str) or not _SID.match(sid):
        raise ApiError(400, "BAD_ID", "升级任务编号不合法")
    work = UPGRADE_DIR / sid
    info_file = work / "info.json"
    if not info_file.is_file() or not (work / "new").is_dir():
        raise ApiError(404, "NOT_FOUND", "升级包已不存在（可能已被清理），请重新上传")
    try:
        return work, json.loads(info_file.read_text(encoding="utf-8"))
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise ApiError(404, "NOT_FOUND", "升级包信息损坏，请重新上传")


def cancel(sid):
    with _lock:
        st = read_state() or {}
        if st.get("id") == sid and st.get("stage") not in FINAL:
            raise ApiError(409, "UPGRADE_BUSY", "这个升级正在执行，不能取消")
        work, _ = _load_staging(sid)
        shutil.rmtree(work, ignore_errors=True)
        return {"ok": True}


# ---------------------------------------------------------------- 备份与执行
def _pre_backup(db):
    """升级前留底：SQLite 模式做一份整库备份；MySQL 模式数据不在本机，只留配置文件。"""
    backup_name, note = None, ""
    if dbmod.current_storage() == "sqlite":
        from .backup import _write_snapshot, build_backup_zip
        backup_name = _write_snapshot("pre-upgrade", build_backup_zip(db))
        note = "已把当前全部数据（含密钥）保存为升级前备份，可在「备份与恢复」里下载或恢复"
    else:
        note = "当前使用 MySQL 存储，数据不在本机：请自行确认数据库已有备份（本机配置文件已另存一份）"
    return backup_name, note


def prepare(sid, db):
    with _lock:
        work, rec = _load_staging(sid)
        if parse_version(rec["version"]) is None or \
                parse_version(rec["version"]) <= parse_version(current_version()):
            raise ApiError(400, "NOT_NEWER", "升级包的版本不高于当前版本，无需升级")
        if not rec.get("prepared"):
            backup_name, note = _pre_backup(db)
            if CONFIG_FILE.is_file():
                shutil.copyfile(str(CONFIG_FILE), str(work / "config.json.bak"))
            rec.update(prepared=True, backup=backup_name, backup_note=note)
            (work / "info.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2),
                                            encoding="utf-8")
        return {"id": sid, "backup": rec.get("backup"), "backup_note": rec.get("backup_note"),
                "config_saved": (work / "config.json.bak").is_file()}


def bind_host():
    return os.environ.get("IPAM_BIND_HOST") or os.environ.get("IPAM_HOST") or "0.0.0.0"


def bind_port():
    for key in ("IPAM_BIND_PORT", "IPAM_PORT"):
        v = os.environ.get(key)
        if v and str(v).isdigit():
            return int(v)
    return 8765


def write_state(**fields):
    UPGRADE_DIR.mkdir(parents=True, exist_ok=True)
    state = read_state() or {}
    state.update(fields)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(STATE_FILE))


def _assert_idle():
    st = read_state() or {}
    if st.get("stage") and st["stage"] not in FINAL:
        raise ApiError(409, "UPGRADE_BUSY", "已有一个升级正在进行，请等它结束")


def _build_plan(sid, rec, new_dir, files, to_version, username, backup, rollback=False,
                remove=()):
    work = UPGRADE_DIR / sid
    return {
        "id": sid, "install_dir": str(ROOT_DIR), "new_dir": str(new_dir),
        "work_dir": str(work), "old_dir": str(work / "old"),
        "state_file": str(STATE_FILE), "log": str(LOG_FILE),
        "app_pid": os.getpid(), "host": bind_host(), "port": bind_port(),
        "python": sys.executable, "from_version": current_version(),
        "to_version": to_version, "backup": backup, "by": username,
        "files": list(files), "remove": list(remove),
        "stop_timeout": 40, "start_timeout": 150,
        "rollback": bool(rollback),
    }


def _launch_helper(helper, work, plan):
    """拉起独立执行器：没有控制台窗口，和本进程脱离，本进程退出后它继续运行。"""
    out = open(str(Path(work) / "helper.out"), "ab")
    try:
        kwargs = dict(cwd=str(work), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                      close_fds=True)
        cmd = [sys.executable, "-I", str(helper), str(Path(work) / "plan.json")]
        if IS_WIN:
            # 没有控制台窗口，和本进程脱离。先试着连作业对象也脱离（服务不跟着拉起它的
            # 会话一起被回收），系统不允许时退回普通方式
            base = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            for flags in (base | 0x01000000, base):  # CREATE_BREAKAWAY_FROM_JOB
                try:
                    return subprocess.Popen(cmd, creationflags=flags, **kwargs)
                except OSError:
                    if flags == base:
                        raise
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen(cmd, **kwargs)
    finally:
        out.close()


def _wait_helper(sid, timeout=15.0):
    """等执行器接手：它一启动就会把状态从 launching 改成 waiting。
    等不到说明执行器根本没跑起来——这时绝不能停服务，照常运行并报错。"""
    end = time.time() + timeout
    while time.time() < end:
        st = read_state() or {}
        if st.get("id") == sid and st.get("stage") not in (None, "", "launching"):
            return True
        time.sleep(0.25)
    return False


def _schedule_exit(sid, delay=1.5):
    """让本进程在响应发出去之后正常关闭——前提是执行器已经接手。
    uvicorn 在主线程装了 SIGTERM 处理器：收到后不再接新连接、等手上的请求做完、
    跑 lifespan 收尾，然后退出。执行器等不到的话会在超时后强制结束。"""
    loop = asyncio.get_running_loop()

    def _exit():
        try:
            signal.raise_signal(signal.SIGTERM)
        except Exception:
            pass

    def _later():
        if not _wait_helper(sid):
            write_state(id=sid, stage="failed",
                        error="升级执行器没有启动（请查看 {}）".format(LOG_FILE),
                        message="升级执行器没有启动，服务照常运行，没有被停止；请查看日志后重试")
            return
        time.sleep(delay)
        try:
            loop.call_soon_threadsafe(_exit)
        except RuntimeError:
            pass                      # 事件循环已经关了

    threading.Thread(target=_later, daemon=True, name="ipam-upgrade-exit").start()


def _start(plan):
    work = Path(plan["work_dir"])
    helper = work / "helper.py"             # 用副本：安装目录里的原文件马上要被替换
    shutil.copyfile(str(HELPER_SRC), str(helper))
    (work / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    write_state(id=plan["id"], stage="launching", message="正在启动升级",
                started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                from_version=plan["from_version"], to_version=plan["to_version"],
                backup=plan.get("backup"), by=plan.get("by"), rollback=plan["rollback"])
    try:
        _launch_helper(helper, work, plan)
    except Exception as e:
        # 执行器没拉起来：状态不能停在 launching（会被当成进行中），服务照常运行
        write_state(id=plan["id"], stage="failed", error=str(e),
                    message="升级执行器没能启动（{}），服务照常运行".format(e))
        raise ApiError(500, "UPGRADE_LAUNCH_FAILED",
                       "升级执行器没能启动：{}。服务照常运行，请查看日志".format(e))
    _schedule_exit(plan["id"])


def apply(sid, username):
    with _lock:
        work, rec = _load_staging(sid)
        if not rec.get("prepared"):
            raise ApiError(400, "NOT_PREPARED", "请先完成升级前备份")
        target = parse_version(rec["version"])
        if target is None or target <= parse_version(current_version()):
            raise ApiError(400, "NOT_NEWER", "升级包的版本不高于当前版本，无需升级")
        missing = [p for p in rec["files"] if not (work / "new" / p).is_file()]
        if missing:
            raise ApiError(400, "BAD_PACKAGE", "暂存的升级包不完整（缺少 %d 个文件），请重新上传" % len(missing))
        _assert_idle()
        plan = _build_plan(sid, rec, work / "new", rec["files"], rec["version"], username,
                           rec.get("backup"))
        _start(plan)
        return {"ok": True, "id": sid}


def rollback(username, db):
    """回退到上一次升级之前的版本（用那次留下的 old/ 目录，流程与升级完全相同）。"""
    with _lock:
        ok, reason = support()
        if not ok:
            raise ApiError(400, "UPGRADE_UNSUPPORTED", reason)
        st = read_state() or {}
        if st.get("stage") != "done" or not st.get("id") or st.get("rollback"):
            raise ApiError(400, "NO_ROLLBACK", "没有可以回退的升级（只有刚升级成功、且旧版本文件还在时才能回退）")
        old_dir = UPGRADE_DIR / st["id"] / "old"
        files = sorted(p.relative_to(old_dir).as_posix() for p in old_dir.rglob("*") if p.is_file())
        if not files:
            raise ApiError(400, "NO_ROLLBACK", "上一版本的程序文件已被清理，无法回退")
        _assert_idle()
        backup_name, _ = _pre_backup(db)
        sid = "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3))
        work = UPGRADE_DIR / sid
        work.mkdir(parents=True, exist_ok=True)
        if CONFIG_FILE.is_file():
            shutil.copyfile(str(CONFIG_FILE), str(work / "config.json.bak"))
        plan = _build_plan(sid, None, old_dir, files, st.get("from_version"), username,
                           backup_name, rollback=True, remove=st.get("added") or [])
        _start(plan)
        return {"ok": True, "id": sid, "to_version": st.get("from_version")}


# ---------------------------------------------------------------- 状态
def read_state():
    if not STATE_FILE.is_file():
        return None
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(st, dict):
        return None
    # 执行器中途被终止（比如服务器断电）：阶段会永远停在中间，记成失败，免得以后再也升不了
    if st.get("stage") and st["stage"] not in FINAL:
        started = str(st.get("started_at") or "")
        try:
            age = time.time() - datetime.strptime(started, "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            age = 0
        if started and age > 1800:
            st.update(stage="failed", message="上次升级没有执行完（执行器可能被终止），请查看日志后重新升级")
            write_state(**st)
    return st


def public_state():
    st = read_state()
    if not st:
        return None
    keys = ("id", "stage", "message", "error", "from_version", "to_version", "started_at",
            "finished_at", "installed", "added", "backup", "by", "rollback")
    out = {k: st.get(k) for k in keys}
    old_dir = UPGRADE_DIR / str(st.get("id") or "") / "old"
    out["old_dir"] = str(old_dir) if old_dir.is_dir() else None
    return out


def info():
    supported, reason = support()
    st = read_state() or {}
    rollback_to = None
    if supported and st.get("stage") == "done" and not st.get("rollback") and st.get("id"):
        old_dir = UPGRADE_DIR / st["id"] / "old"
        has_old = old_dir.is_dir() and any(p.is_file() for p in old_dir.rglob("*"))
        if has_old:
            rollback_to = st.get("from_version")
    return {
        "supported": supported, "reason": reason,
        "current_version": current_version(),
        "install_dir": str(ROOT_DIR), "log": str(LOG_FILE),
        "max_upload_mb": MAX_ZIP // (1024 * 1024),
        "last": public_state(),
        "in_progress": bool(st) and st.get("stage") not in FINAL,
        "rollback_to": rollback_to,
    }
