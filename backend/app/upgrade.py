# -*- coding: utf-8 -*-
"""在线升级（应用内部分）：检查升级包 → 升级前备份 → 交给独立执行器替换文件并重启。

用户视角的流程：
  1. 上传升级包（release.bat 生成的版本目录压缩成的 zip，或 make_upgrade.py 生成的 zip）
  2. 页面显示包里的版本号、升级说明、数据库预检结果和签名状态，用户确认继续
  3. 自动留一份升级前备份（「备份与恢复」列表里能看到；SQLite 的可以直接恢复）
  4. 用户再次确认 → IPAM 拉起独立执行器 tools/upgrade_apply.py，等它回执后自己正常退出；
     之后由执行器完成：换程序文件 → 重新启动 → 新版本起不来就换回旧文件

数据库、配置、备份、日志都在 backend/data、backend/config.json、backend/backups、
backend/logs 里，换文件时一律不动（升级过程本身也不写 config.json），所以升级不需要
导出再导入数据。

目录约定（都在 backend/data/upgrade/ 下，不进发布包、不入库）：
  <id>/new/        解压出来的升级包
  <id>/old/        被替换掉的旧程序文件（回退用）
  <id>/plan.json   交给执行器的全部信息
  state.json       最近一次升级的阶段与结果
  history.json     最近 50 次升级 / 回退
"""
import asyncio
import base64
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

from . import audit
from . import db as dbmod
from . import maintenance
from .errors import ApiError
from .settings import CONFIG_FILE, load_config, save_config
from .version import APP_NAME, APP_VERSION

IS_WIN = sys.platform == "win32"

APP_DIR = Path(__file__).resolve().parent.parent      # backend/
ROOT_DIR = APP_DIR.parent                             # 安装目录（backend 的上一级）
UPGRADE_DIR = dbmod.DATA_DIR / "upgrade"
STATE_FILE = UPGRADE_DIR / "state.json"
HISTORY_FILE = UPGRADE_DIR / "history.json"
LOG_FILE = APP_DIR / "logs" / "upgrade.log"
HELPER_SRC = ROOT_DIR / "tools" / "upgrade_apply.py"

MANIFEST = "release.json"          # 发布目录里的清单（tools/make_release.py 生成）
# 升级包根目录下的说明文件：只用来读版本和校验，不装进安装目录
META_FILES = {MANIFEST, "版本信息.txt", "upgrade.json"}
MAX_ZIP = 400 * 1024 * 1024
MAX_TOTAL = 2 * 1024 * 1024 * 1024
MAX_FILES = 20000
HISTORY_MAX = 50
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
# 升级前数据库预检：这些表和列必须在（缺了说明库不对，换完版本也跑不起来）
CORE_TABLES = ("users", "switches", "subnets", "arp_entries")
CORE_COLUMNS = {
    "users": ("id", "username", "password_hash"),
    "switches": ("id", "name", "ip"),
    "subnets": ("id", "cidr"),
    "arp_entries": ("ip", "switch_id"),
}

_lock = threading.Lock()
_VER = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?\s*([-+][\w.\-+]*)?")
_BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
_DEVICE = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} \
    | {"LPT%d" % i for i in range(1, 10)}
_SID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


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
    return APP_VERSION


def _compare(ver):
    """升级包版本与当前版本比。返回 (目标版本元组, 是否与当前版本相同)。认不出或低于当前版本的报错。"""
    target, here = parse_version(ver), parse_version(APP_VERSION)
    if target is None:
        raise ApiError(400, "BAD_PACKAGE", "认不出升级包的版本号：%s" % ver)
    if target < here:
        raise ApiError(400, "NOT_NEWER",
                       "升级包 v%s 不高于当前版本 v%s，不能降级" % (ver, APP_VERSION))
    return target, target == here


def release_notes(text, version):
    """从 README「更新记录」里取出某个版本的标题和各条要点。返回 (标题, [要点…])。
    只用于没有清单的旧式发布包；tools/release_common.py 里的同名函数保持一致。"""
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
        # 整个版本目录被压缩时，最外层是目录名（如 v1.16.0/），要去掉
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


def _preflight_python(new_dir, staged):
    """替换之前先把包里的 Python 文件都编译一遍：语法错误的包不能把服务换成起不来的版本。"""
    for rel in staged:
        if not rel.endswith(".py"):
            continue
        try:
            compile((Path(new_dir) / rel).read_bytes(), rel, "exec")
        except Exception as e:
            raise ApiError(400, "BAD_PYTHON",
                           "升级包里的 %s 有语法错误，不是可用的版本：%s" % (rel, str(e)[:200]))


def read_release_info(new_dir):
    """从解压后的升级包里读版本号与升级说明。
    优先级：release.json 清单 → 《版本信息.txt》（升级说明取包内 README）→ version.py / main.py。"""
    mf = Path(new_dir) / MANIFEST
    if mf.is_file():
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            data = None
        # 有清单就必须是本系统的清单：不能读不懂就当旧式包放过去，那样等于跳过了逐文件校验
        if not isinstance(data, dict) or data.get("app") != APP_NAME or not data.get("version"):
            raise ApiError(400, "BAD_MANIFEST",
                           "升级包里的 release.json 读不出来，或者不是 Nebula IPAM 的发布清单")
        fmt = data.get("format", 1)
        if not isinstance(fmt, int) or fmt < 1 or fmt > 2:
            raise ApiError(400, "BAD_MANIFEST",
                           "升级包清单的格式版本（%s）这个版本不认识，请先把 IPAM 升到最新" % fmt)
        return {"version": str(data["version"]), "built_at": str(data.get("built_at") or ""),
                "commit": str(data.get("commit") or ""),
                "summary": str(data.get("summary") or ""),
                "notes": [str(x) for x in (data.get("notes") or []) if str(x).strip()],
                "requires_restart": bool(data.get("requires_restart", True)),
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
        for py in (Path(new_dir) / "backend" / "app" / "version.py",
                   Path(new_dir) / "backend" / "app" / "main.py"):
            m = re.search(r'(?:APP_VERSION|version)\s*=\s*"([\w.\-]+)"',
                          py.read_text(encoding="utf-8")) if py.is_file() else None
            if m:
                version, source = m.group(1), "code"
                break
    if not version:
        raise ApiError(400, "BAD_PACKAGE",
                       "认不出升级包的版本号：请上传 release.bat 生成的版本目录压缩成的 zip")
    readme = Path(new_dir) / "README.md"
    summary, notes = (release_notes(readme.read_text(encoding="utf-8"), version)
                      if readme.is_file() else ("", []))
    return {"version": version, "built_at": built, "commit": "", "summary": summary,
            "notes": notes, "requires_restart": True, "source": source, "manifest": None}


def _verify_manifest(new_dir, manifest, staged):
    """发布清单里有每个文件的 SHA-256：核对升级包是否完整、有没有被改动过。
    清单之外的文件也不许有（签名只覆盖清单，多出来的文件没人担保）。"""
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        return False
    expected = {}
    for e in entries:
        # 说明文件不参与校验：清单装不下自己的校验值，《版本信息.txt》由它生成
        if isinstance(e, dict) and e.get("path"):
            p = str(e["path"]).replace("\\", "/")
            if p not in META_FILES:
                expected[p] = str(e.get("sha256") or "")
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
    extra = sorted(p for p in staged if p not in expected and p not in META_FILES)
    if extra:
        raise ApiError(400, "BAD_PACKAGE",
                       "升级包里有 %d 个清单之外的文件（如 %s），包可能被改动过，已拒绝"
                       % (len(extra), ", ".join(extra[:3])))
    return True


# ---------------------------------------------------------------- 签名
def _canonical_manifest(manifest):
    """签名覆盖的内容：清单去掉 signature 字段后的规范化 JSON（与 tools/release_common.py 一致）。"""
    body = {k: v for k, v in (manifest or {}).items() if k != "signature"}
    return json.dumps(body, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _load_public_key(text):
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    return load_pem_public_key(text.encode("utf-8"))


def signature_config():
    """(公钥 PEM 文本, 是否强制签名, 公钥来源)。公钥可以直接写在 config.json 里，
    也可以写成 file:<路径> 指向一个文件。"""
    cfg = load_config()
    key = str(cfg.get("upgrade_public_key") or "").strip()
    source = "config"
    if key.lower().startswith("file:"):
        source = "file"
        try:
            key = Path(key[5:].strip()).read_text(encoding="utf-8").strip()
        except OSError:
            key = ""
    return key, bool(cfg.get("upgrade_require_signature")), source


def _check_signature(manifest):
    """返回 (是否验签通过, 状态, 说明)。带签名但验不过的直接拒绝；未签名只在强制签名时拒绝。
    签名只担保清单本身，所以签名有效还必须同时通过逐文件校验，否则等于没签。"""
    required = signature_config()[1]
    sig = (manifest or {}).get("signature")
    ok, status, message = False, "unsigned", "升级包未签名"
    if isinstance(sig, dict) and sig:
        key_text = signature_config()[0]
        if not key_text:
            status, message = "no_public_key", "升级包带签名，但本机没有配置升级公钥"
        else:
            try:
                key = _load_public_key(key_text)
                key.verify(base64.b64decode(str(sig.get("value") or ""), validate=True),
                           _canonical_manifest(manifest))
                ok, status, message = True, "verified", "签名有效（Ed25519）"
            except ApiError:
                raise
            except Exception as e:
                raise ApiError(400, "BAD_SIGNATURE",
                               "升级包签名校验失败（%s）：包不是这台机器配置的公钥所对应的私钥签的，"
                               "或签完之后又被改过" % type(e).__name__)
    if required and not ok:
        raise ApiError(400, "SIGNATURE_REQUIRED",
                       "本机要求升级包必须带有效签名：%s" % message)
    return ok, status, message


def set_security(public_key, require_signature, username=""):
    """保存升级公钥与「强制签名」开关（写在 config.json）。"""
    key = str(public_key or "").strip()
    if key:
        try:
            _load_public_key(key)
        except Exception as e:
            raise ApiError(400, "BAD_PUBLIC_KEY", "升级公钥不是有效的 PEM 公钥：%s" % e)
    if require_signature and not key:
        raise ApiError(400, "KEY_REQUIRED", "启用强制签名前必须先填写升级公钥")
    cfg = load_config()
    if key:
        cfg["upgrade_public_key"] = key
    else:
        cfg.pop("upgrade_public_key", None)
    cfg["upgrade_require_signature"] = bool(require_signature)
    save_config(cfg)
    audit.log("upgrade.security", username=username, role="admin",
              detail={"configured": bool(key), "require_signature": bool(require_signature)})
    return {"public_key": key, "configured": bool(key), "key_source": "config",
            "require_signature": bool(require_signature)}


def security_info():
    key, required, source = signature_config()
    return {"public_key": key, "configured": bool(key), "key_source": source,
            "require_signature": required}


# ---------------------------------------------------------------- 数据库预检
def _configured_storage():
    """config.json 里选择的存储类型。"""
    cfg = load_config()
    return str((cfg.get("storage") or {}).get("type") or "sqlite").lower()


def database_check():
    """升级前的数据库检查：模式是否一致、能否连上、核心表与关键列在不在、有没有待执行的迁移。
    结果直接进升级确认弹窗，不包含数据库口令。"""
    configured = _configured_storage()
    actual = dbmod.current_storage()
    info = {
        "configured_storage": configured, "storage": actual,
        "fallback": bool(dbmod.is_fallback()), "ready": bool(dbmod.is_ready()),
        "ok": False, "server_version": "", "database": "",
        "missing_tables": [], "missing_columns": {},
        "schema_version": "", "pending_migrations": [],
        "warning": "", "checked_at": _now(),
    }
    if not info["ready"]:
        info["warning"] = "数据库当前未连接：%s" % (dbmod.last_error() or "未知原因")
        return info
    schema = dbmod.schema_status()
    info["schema_version"] = schema.get("current", "")
    info["pending_migrations"] = schema.get("pending", [])
    if configured == "mysql" and actual == "sqlite":
        info["warning"] = ("配置为 MySQL，但当前实际运行 SQLite%s；为避免升级重启后数据库模式切换，"
                           "请先恢复 MySQL 连接，或在系统设置里明确切回 SQLite，再进行升级"
                           % ("（MySQL 回退模式）" if info["fallback"] else ""))
        return info
    try:
        from sqlalchemy import inspect as sa_inspect, text

        engine = dbmod.get_engine()
        if engine is None:
            raise RuntimeError("数据库引擎未初始化")
        with engine.connect() as conn:
            conn.execute(text("SELECT 1")).scalar()
            if actual == "mysql":
                info["server_version"] = str(conn.execute(text("SELECT VERSION()")).scalar() or "")
                info["database"] = str(conn.execute(text("SELECT DATABASE()")).scalar() or "")
            else:
                info["server_version"] = str(conn.execute(text("SELECT sqlite_version()")).scalar() or "")
        insp = sa_inspect(engine)
        tables = set(insp.get_table_names())
        missing = [t for t in CORE_TABLES if t not in tables]
        info["missing_tables"] = missing
        missing_columns = {}
        for table, columns in CORE_COLUMNS.items():
            if table in tables:
                present = {c["name"] for c in insp.get_columns(table)}
                absent = [c for c in columns if c not in present]
                if absent:
                    missing_columns[table] = absent
        info["missing_columns"] = missing_columns
        problems = []
        if schema.get("pending"):
            problems.append("有待执行的数据库迁移：" + "、".join(schema["pending"]))
        if missing:
            problems.append("缺少核心表：" + "、".join(missing))
        for table, absent in missing_columns.items():
            problems.append("%s 缺少列：%s" % (table, "、".join(absent)))
        if schema.get("error"):
            problems.append("迁移状态读不出来：%s" % schema["error"])
        info["ok"] = not problems
        info["warning"] = "；".join(problems)
    except Exception as e:
        info["ok"] = False
        info["warning"] = "数据库检查失败：%s" % e
    return info


# ---------------------------------------------------------------- 升级前备份
def _mysqldump_sql(storage):
    """本机装了 mysqldump / mariadb-dump 就导出一份能直接导入的 SQL；没装返回 None。"""
    tool = shutil.which("mysqldump") or shutil.which("mariadb-dump")
    if not tool:
        return None
    env = os.environ.copy()
    env["MYSQL_PWD"] = str(storage.get("password") or "")      # 口令走环境变量，不进命令行
    cmd = [tool,
           "--host=%s" % (storage.get("host") or "127.0.0.1"),
           "--port=%s" % (storage.get("port") or 3306),
           "--user=%s" % (storage.get("user") or "root"),
           "--single-transaction", "--quick", "--routines", "--triggers",
           "--default-character-set=utf8mb4",
           "--databases", str(storage.get("database") or "ipam")]
    r = subprocess.run(cmd, env=env, capture_output=True, timeout=600,
                       creationflags=(subprocess.CREATE_NO_WINDOW if IS_WIN else 0))
    if r.returncode != 0:
        raise RuntimeError("mysqldump 返回 %s：%s" % (
            r.returncode, (r.stderr or b"").decode("utf-8", "replace").strip()[-500:]))
    return r.stdout or None


def _dump_mysql_backup(engine=None):
    """把 MySQL 里的业务表逐表导出成 JSON（不依赖本机装没装 mysqldump，一定做得到）。
    给了 engine 时用它（测试用 SQLite 引擎走同一套逻辑）。返回 (JSON 字节, 各表行数)。"""
    from sqlalchemy import inspect as sa_inspect, text

    engine = engine or dbmod.get_engine()
    if engine is None:
        raise RuntimeError("数据库引擎未初始化")
    with engine.connect() as conn:
        is_mysql = engine.dialect.name == "mysql"
        version = str(conn.execute(text("SELECT VERSION()" if is_mysql
                                        else "SELECT sqlite_version()")).scalar() or "")
        database = str(conn.execute(text("SELECT DATABASE()")).scalar() or "") if is_mysql else ""
        existing = set(sa_inspect(engine).get_table_names())
        tables, counts = [], {}
        for table in dbmod.Base.metadata.sorted_tables:
            if table.name not in existing:
                continue
            rows = conn.execute(table.select()).fetchall()
            records = [dict(row._mapping) for row in rows]
            tables.append({"name": table.name, "columns": [c.name for c in table.columns],
                           "row_count": len(records), "rows": records})
            counts[table.name] = len(records)
    if not tables:
        raise RuntimeError("没有找到可备份的业务表")
    payload = {
        "app": APP_NAME, "format": 1, "kind": "mysql-logical-backup",
        "created_at": _now(), "server_version": version, "database": database,
        "table_counts": counts, "tables": tables,
    }
    return (json.dumps(payload, ensure_ascii=False, default=str, indent=2)
            .encode("utf-8"), counts)


def _mysql_backup(target, engine=None):
    """MySQL 模式的升级前备份：JSON 逻辑导出一定有，本机有 mysqldump 时再附一份 SQL。
    这种包不能在页面里「恢复」，恢复用 tools/restore_mysql_backup.py。"""
    from .backup import BACKUP_DIR
    from .routers.switches import _collect_lock

    sql, sql_error = None, ""
    # 导出期间挡住采集（与切换存储时的数据迁移用同一把锁），免得备份里前后不一致
    with _collect_lock:
        dump_json, counts = _dump_mysql_backup(engine)
        try:
            sql = _mysqldump_sql((load_config().get("storage") or {}))
        except Exception as e:
            sql_error = str(e)
    manifest = {
        "app": APP_NAME, "format": 1, "kind": "pre-upgrade",
        "from_version": APP_VERSION, "to_version": target, "created_at": _now(),
        "storage": "mysql", "database_kind": "mysql", "database_included": True,
        "database_format": "sql+json" if sql else "json",
        "table_counts": counts,
    }
    if sql_error:
        manifest["mysqldump_error"] = sql_error
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stem = "pre-upgrade-v%s-to-v%s-%s" % (APP_VERSION, target, datetime.now().strftime("%Y%m%d-%H%M%S"))
    path, seq = BACKUP_DIR / (stem + ".zip"), 2
    while path.exists():
        path, seq = BACKUP_DIR / ("%s-%d.zip" % (stem, seq)), seq + 1
    tmp = BACKUP_DIR / (path.name + ".tmp")
    try:
        with zipfile.ZipFile(str(tmp), "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("config.json", CONFIG_FILE.read_bytes() if CONFIG_FILE.is_file() else b"{}")
            zf.writestr("mysql-dump.json", dump_json)
            if sql:
                zf.writestr("mysql-dump.sql", sql)
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        os.replace(str(tmp), str(path))
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    total = sum(counts.values())
    if sql:
        note = ("MySQL 模式：已用 mysqldump 导出 SQL，并另存了 %d 张表、共 %d 行的 JSON 逻辑备份；"
                "这种备份不能在页面里直接恢复，需要时在服务器上运行 tools/restore_mysql_backup.py"
                % (len(counts), total))
    else:
        note = ("MySQL 模式：本机没有 mysqldump，只导出了 %d 张表、共 %d 行的 JSON（供核对，不能在页面里恢复，"
                "也不能用 restore_mysql_backup.py 导入）；升级前请先用数据库自己的工具备份%s"
                % (len(counts), total, ("（mysqldump 执行失败：%s）" % sql_error) if sql_error else ""))
    return path.name, note


def _pre_backup(db, target=""):
    """升级前留底：SQLite 模式做一份整库备份（页面里能恢复）；MySQL 模式导出 JSON（有工具时附 SQL）。"""
    if dbmod.current_storage() == "mysql":
        return _mysql_backup(target)
    from .backup import _write_snapshot, build_backup_zip

    name = _write_snapshot("pre-upgrade", build_backup_zip(db))
    return name, "已把当前全部数据（含密钥）保存为升级前备份，可在「备份与恢复」里下载或恢复"


# ---------------------------------------------------------------- 检查升级包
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


def inspect_package(src, digest="", name=""):
    """检查升级包并解压到 backend/data/upgrade/<id>/new/。返回这次暂存的记录。"""
    ok, reason = support()
    if not ok:
        raise ApiError(400, "UPGRADE_UNSUPPORTED", reason)
    UPGRADE_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        return _inspect_locked(src, digest, name)


def _inspect_locked(src, digest="", name=""):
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
        _preflight_python(new_dir, staged)
        info = read_release_info(new_dir)
        verified = _verify_manifest(new_dir, info["manifest"], staged) if info["manifest"] else False
        sig_ok, sig_status, sig_msg = _check_signature(info["manifest"])
        if sig_ok and not verified:
            raise ApiError(400, "BAD_SIGNATURE",
                           "升级包的签名有效，但清单里没有文件校验值，无法确认包里的文件没被改动过")
        here, target = parse_version(APP_VERSION), parse_version(info["version"])
        if target is None:
            raise ApiError(400, "BAD_PACKAGE", "认不出升级包的版本号：%s" % info["version"])
        warnings = []
        if target == here:
            warnings.append("升级包与当前版本相同：将按同版本重新安装（程序文件原样覆盖，数据不动）")
        if not info["manifest"]:
            warnings.append("升级包没有发布清单（release.json），无法逐个文件核对校验值；请确认来源可靠")
        if "wheels" not in {p.split("/")[0] for p in staged}:
            warnings.append("升级包不含 wheels/ 离线依赖：如果新版本增加了依赖，这台机器需要能联网安装")
        if not sig_ok:
            warnings.append(sig_msg)
        if skipped:
            warnings.append("包里带着 %d 个运行数据文件（配置 / 数据库 / 备份 / 日志），不会安装：%s"
                            % (len(skipped), "、".join(skipped[:3])))
        record = {
            "id": sid, "version": info["version"], "built_at": info["built_at"],
            "commit": info["commit"], "summary": info["summary"], "notes": info["notes"],
            "requires_restart": info["requires_restart"], "source": info["source"],
            "verified": verified, "files": staged, "file_count": len(staged),
            "total_size": sum((new_dir / p).stat().st_size for p in staged),
            "skipped": skipped, "staged_at": _now(), "prepared": False, "backup": None,
            "sha256": digest, "name": name, "lower": bool(here and target < here),
            "signature": {"ok": sig_ok, "status": sig_status, "message": sig_msg},
            "warnings": warnings,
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
def _pre_backup_frozen(db, target=""):
    """做升级前备份，期间暂时冻结写接口——备份数据时不希望还有别的请求在写库
    （登录和查询不受影响）。之前已经处于维护中就不动它，留给后面的流程解除。"""
    was = maintenance.is_active()
    if not was:
        maintenance.begin("正在做升级前备份，暂时不能写入")
    try:
        return _pre_backup(db, target)
    finally:
        if not was:
            maintenance.end()


def prepare(sid, db):
    with _lock:
        work, rec = _load_staging(sid)
        _compare(rec["version"])
        # 每次都重新预检：数据库状态可能在上传之后变了（比如 MySQL 掉线回退成了 SQLite）
        check = database_check()
        if not check["ok"]:
            raise ApiError(409, "DB_CHECK_FAILED",
                           "升级前数据库检查没有通过，已中止（没有替换任何文件）：%s" % check["warning"])
        if not rec.get("prepared"):
            backup_name, note = _pre_backup_frozen(db, rec["version"])
            if CONFIG_FILE.is_file():
                shutil.copyfile(str(CONFIG_FILE), str(work / "config.json.bak"))
            rec.update(prepared=True, backup=backup_name, backup_note=note)
            (work / "info.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2),
                                            encoding="utf-8")
        return {"id": sid, "backup": rec.get("backup"), "backup_note": rec.get("backup_note"),
                "config_saved": (work / "config.json.bak").is_file(), "db": check}


def bind_host():
    return os.environ.get("IPAM_BIND_HOST") or os.environ.get("IPAM_HOST") or "0.0.0.0"


def bind_port():
    for key in ("IPAM_BIND_PORT", "IPAM_PORT"):
        v = os.environ.get(key)
        if v and str(v).isdigit():
            return int(v)
    return 8765


def _replace(src, dst):
    """换掉状态 / 升级记录文件。页面在升级期间每秒读一次这两个文件，执行器也在同时写，
    Windows 下文件正被读着或临时文件撞名时 os.replace 会报拒绝访问——稍等重试即可。"""
    for i in range(60):
        try:
            os.replace(str(src), str(dst))
            return
        except PermissionError:
            if i == 59:
                raise
            time.sleep(0.05 if i < 20 else 0.2)        # 先密后疏，总共约 10 秒


def _tmp_name(path):
    """临时文件名带进程号：服务和执行器是两个进程，同时写同一个文件时不互相覆盖。"""
    return path.with_name("%s.%d.tmp" % (path.name, os.getpid()))


def write_state(**fields):
    UPGRADE_DIR.mkdir(parents=True, exist_ok=True)
    state = read_state() or {}
    state.update(fields)
    tmp = _tmp_name(STATE_FILE)
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    _replace(tmp, STATE_FILE)


def _read_history():
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def _write_history(items):
    UPGRADE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_name(HISTORY_FILE)
    tmp.write_text(json.dumps(items[:HISTORY_MAX], ensure_ascii=False, indent=2),
                   encoding="utf-8")
    _replace(tmp, HISTORY_FILE)


def _add_history(entry):
    _write_history([entry] + [x for x in _read_history() if x.get("id") != entry.get("id")])


def _update_history(upgrade_id, **fields):
    """把升级记录里对应这一条改成最终结果（值为 None 的字段不动）。"""
    items = _read_history()
    hit = False
    for item in items:
        if item.get("id") == upgrade_id:
            item.update({k: v for k, v in fields.items() if v is not None})
            hit = True
    if hit:
        _write_history(items)


def _entry_from_state(st):
    return {"id": st.get("id"), "at": st.get("started_at"), "finished_at": st.get("finished_at"),
            "action": "rollback" if st.get("rollback") else "upgrade", "by": st.get("by"),
            "from_version": st.get("from_version"), "to_version": st.get("to_version"),
            "backup": st.get("backup"), "stage": st.get("stage"), "message": st.get("message"),
            "error": st.get("error"), "installed": st.get("installed"), "added": st.get("added")}


def history():
    """最近 50 次升级 / 回退，新的在前。v1.15.2 的执行器还不写升级记录：那一次的结果从状态文件里补出来。"""
    audit_outcome()
    items = _read_history()
    st = read_state() or {}
    if st.get("id") and st.get("stage") in FINAL and not any(x.get("id") == st["id"] for x in items):
        items = [_entry_from_state(st)] + items
    return items


def audit_outcome():
    """把上一次升级 / 回退的结果补记进操作审计（执行器是独立进程，写不了数据库；最终结果只有它知道）。
    服务启动时调一次；执行器要等新进程应答之后才写最终结果，所以页面读取升级信息时也调——
    已经记过的（audited）直接返回。"""
    try:
        with _lock:
            st = read_state() or {}
            stage = st.get("stage")
            if not st.get("id") or stage not in FINAL or st.get("audited"):
                return
            if dbmod.get_session_factory() is None:
                return                    # 数据库没连上：留着，下次再补
            audit.log({"done": "upgrade.done", "rolled_back": "upgrade.rolled_back",
                       "failed": "upgrade.failed"}[stage],
                      username=str(st.get("by") or ""), role="admin",
                      target="v%s" % (st.get("to_version") or "?"),
                      detail={"id": st.get("id"), "from": st.get("from_version"),
                              "started_at": st.get("started_at"), "finished_at": st.get("finished_at"),
                              "message": st.get("message"), "error": st.get("error"),
                              "backup": st.get("backup"), "installed": st.get("installed")})
            write_state(audited=True)
    except Exception:
        pass


def _assert_idle():
    st = read_state() or {}
    if st.get("stage") and st["stage"] not in FINAL:
        raise ApiError(409, "UPGRADE_BUSY", "已有一个升级正在进行，请等它结束")


def _build_plan(sid, new_dir, files, to_version, username, backup, rollback=False, remove=()):
    work = UPGRADE_DIR / sid
    return {
        "id": sid, "install_dir": str(ROOT_DIR), "new_dir": str(new_dir),
        "work_dir": str(work), "old_dir": str(work / "old"),
        "state_file": str(STATE_FILE), "history_file": str(HISTORY_FILE), "log": str(LOG_FILE),
        "app_pid": os.getpid(), "host": bind_host(), "port": bind_port(),
        "python": sys.executable, "from_version": APP_VERSION,
        "to_version": to_version, "backup": backup, "by": username,
        # 根目录的说明文件（清单、《版本信息.txt》）只是包的说明书，不装进安装目录
        "files": [f for f in files if f not in META_FILES],
        "meta_skipped": sorted(f for f in files if f in META_FILES),
        "remove": list(remove),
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


def _wait_helper(sid, proc=None, work=None, timeout=30.0):
    """等执行器接手：它一启动就会把状态从 launching 改成 waiting。
    等不到说明执行器根本没跑起来——这时绝不能停服务，照常运行并报错。
    执行器是独立的 Python 进程，装有杀毒软件的机器上可能起得慢，所以给足 30 秒；
    但进程本身已经退出就不用等了，马上按失败处理。返回 (是否接手, 执行器的输出)。"""
    end = time.time() + timeout
    while time.time() < end:
        st = read_state() or {}
        if st.get("id") == sid and st.get("stage") not in (None, "", "launching"):
            return True, ""
        if proc is not None and proc.poll() is not None:
            break
        time.sleep(0.25)
    return False, _helper_output(work)


def _helper_output(work, limit=400):
    """执行器的标准输出 / 报错：它没来得及写升级日志就退出时，原因只在这里。"""
    try:
        text = (Path(work) / "helper.out").read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return ""
    return text[-limit:]


def _schedule_exit(sid, proc=None, work=None, delay=1.5):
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
        ok, out = _wait_helper(sid, proc, work)
        if not ok:
            msg = "升级执行器没有启动，服务照常运行，没有被停止；请查看日志后重试"
            error = "升级执行器没有启动（请查看 {}）".format(LOG_FILE)
            if out:
                error += "。执行器的输出：" + out
            write_state(id=sid, stage="failed", error=error, message=msg)
            _update_history(sid, stage="failed", message=msg, finished_at=_now())
            maintenance.end()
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
                started_at=_now(), audited=False,
                from_version=plan["from_version"], to_version=plan["to_version"],
                backup=plan.get("backup"), by=plan.get("by"), rollback=plan["rollback"])
    try:
        proc = _launch_helper(helper, work, plan)
    except Exception as e:
        # 执行器没拉起来：状态不能停在 launching（会被当成进行中），服务照常运行
        write_state(id=plan["id"], stage="failed", error=str(e),
                    message="升级执行器没能启动（{}），服务照常运行".format(e))
        raise ApiError(500, "UPGRADE_LAUNCH_FAILED",
                       "升级执行器没能启动：{}。服务照常运行，请查看日志".format(e))
    _schedule_exit(plan["id"], proc, work)


def apply(sid, username):
    with _lock:
        work, rec = _load_staging(sid)
        if not rec.get("prepared"):
            raise ApiError(400, "NOT_PREPARED", "请先完成升级前备份")
        _compare(rec["version"])
        missing = [p for p in rec["files"] if not (work / "new" / p).is_file()]
        if missing:
            raise ApiError(400, "BAD_PACKAGE", "暂存的升级包不完整（缺少 %d 个文件），请重新上传" % len(missing))
        _assert_idle()
        plan = _build_plan(sid, work / "new", rec["files"], rec["version"], username,
                           rec.get("backup"))
        _add_history({
            "id": sid, "at": _now(), "action": "upgrade", "stage": "running", "by": username,
            "from_version": APP_VERSION, "to_version": rec["version"],
            "package": rec.get("name") or "", "sha256": rec.get("sha256") or "",
            "verified": bool(rec.get("verified")),
            "signature": (rec.get("signature") or {}).get("status") or "unsigned",
            "backup": rec.get("backup"),
        })
        audit.log("upgrade.apply", username=username, role="admin",
                  target="v%s" % rec["version"],
                  detail={"from": APP_VERSION, "package": rec.get("name"),
                          "sha256": rec.get("sha256"), "verified": bool(rec.get("verified")),
                          "signature": (rec.get("signature") or {}).get("status"),
                          "backup": rec.get("backup")})
        # 从这里起到进程退出：别的写请求一律回「维护中」，不让一个马上要停的进程再接新的写入
        maintenance.begin("在线升级：服务即将停止并替换程序文件，暂时不能写入")
        try:
            _start(plan)
        except Exception:
            maintenance.end()
            _update_history(sid, stage="failed", message="升级执行器没能启动，服务照常运行",
                            finished_at=_now())
            raise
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
        check = database_check()
        if not check["ok"]:
            raise ApiError(409, "DB_CHECK_FAILED",
                           "回退前数据库检查没有通过，已中止：%s" % check["warning"])
        backup_name, _ = _pre_backup_frozen(db, st.get("from_version"))
        sid = "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3))
        work = UPGRADE_DIR / sid
        work.mkdir(parents=True, exist_ok=True)
        if CONFIG_FILE.is_file():
            shutil.copyfile(str(CONFIG_FILE), str(work / "config.json.bak"))
        plan = _build_plan(sid, old_dir, files, st.get("from_version"), username,
                           backup_name, rollback=True, remove=st.get("added") or [])
        _add_history({
            "id": sid, "at": _now(), "action": "rollback", "stage": "running", "by": username,
            "from_version": APP_VERSION, "to_version": st.get("from_version"),
            "backup": backup_name,
        })
        audit.log("upgrade.rollback", username=username, role="admin",
                  target="v%s" % (st.get("from_version") or "?"),
                  detail={"from": APP_VERSION, "backup": backup_name})
        maintenance.begin("版本回退：服务即将停止并恢复上一版本的程序文件，暂时不能写入")
        try:
            _start(plan)
        except Exception:
            maintenance.end()
            _update_history(sid, stage="failed", message="回退执行器没能启动，服务照常运行",
                            finished_at=_now())
            raise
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
            "finished_at", "installed", "added", "backup", "by", "rollback", "warnings", "db")
    out = {k: st.get(k) for k in keys}
    old_dir = UPGRADE_DIR / str(st.get("id") or "") / "old"
    out["old_dir"] = str(old_dir) if old_dir.is_dir() else None
    return out


def info():
    audit_outcome()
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
        "current_version": APP_VERSION,
        "install_dir": str(ROOT_DIR), "log": str(LOG_FILE),
        "max_upload_mb": MAX_ZIP // (1024 * 1024),
        "last": public_state(),
        "in_progress": bool(st) and st.get("stage") not in FINAL,
        "rollback_to": rollback_to,
        "db": database_check() if supported else None,
        "security": security_info(),
        "maintenance": maintenance.snapshot(),
    }
