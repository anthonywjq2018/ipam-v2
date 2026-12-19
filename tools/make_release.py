# -*- coding: utf-8 -*-
"""生成发布副本：把当前项目复制成一份干净的、可直接拷到其他电脑部署的文件夹。

用法（项目根目录）：
    python tools/make_release.py            生成 版本/<项目名>/v<版本号>/
    python tools/make_release.py -f         目标版本目录已存在且不是本脚本生成时，强制覆盖
    python tools/make_release.py --out DIR  指定输出根目录（默认项目同级的 版本/）
    双击根目录 release.bat 等同第一条。

发布副本 = 项目文件 + wheels/ 离线依赖包 + 版本信息.txt + release.json（机器可读的
版本号、升级说明、每个文件的 SHA-256，可选带 Ed25519 签名；「版本升级」上传升级包时
据此读取和校验），不含 .git、backend/data（数据库）、backend/config.json（密钥）、
backend/backups、__pycache__、日志与临时文件——目标机首次启动会自动生成全新的数据与密钥。
复制完成后自检：必需文件齐全、未混入运行数据、未混入本机密钥；不通过则不保留输出。

只给已在运行的实例做升级、不需要整份发布副本时，用 tools/make_upgrade.py 直接生成 zip。
"""
import argparse
import fnmatch
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_common import (ROOT, MANIFEST, NOTES_FILE, build_manifest,  # noqa: E402
                            detect_version, file_entries, manifest_json,
                            read_release_notes, sign_manifest, notes_text)

MARK = "本目录由 tools/make_release.py 生成"

# 运行数据与密钥（相对项目根目录），绝不外带。
# 根目录下若已有《版本信息.txt》/ release.json，只能是以前生成的（比如在一个发布目录里
# 又跑了一次本脚本，或这个目录是被在线升级过的安装目录），不能当项目文件带走——
# 否则清单里记的会是它自己的旧校验值
EXACT = {".git", "backend/config.json", "backend/data", "backend/backups",
         "backend/logs", MANIFEST, NOTES_FILE, "upgrade.json"}
# 任意层级都跳过的目录名 / 文件名通配
SKIP_DIRS = {"__pycache__", ".venv", "venv", ".pytest_cache", ".idea", ".vscode"}
SKIP_FILES = ("*.pyc", "*.pyo", "*.log", "*.db", "*.db.bak", "*.db-wal", "*.db-shm",
              "pre-switch-*.db", "tmp_*.py", "*.ipam-bak")
# 测试脚本在中断时可能留下的临时目录
_TEST_LEFTOVERS = ("_ipam_upgrade_test", "_ipam_migration_test", "_ipam_rbac_test")
# 发布副本必须具备的文件
REQUIRED = ("start.bat", "stop.bat", "backend/run.py", "backend/requirements.txt",
            "backend/app/version.py", "tools/upgrade_apply.py", "frontend/index.html",
            "README.md")
# 不做密钥扫描的二进制文件
BINARY = {".whl", ".docx", ".zip", ".png", ".jpg", ".jpeg", ".gif", ".ico"}


def human(n: float) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return ("%d %s" if unit == "B" else "%.1f %s") % (size, unit)
        size /= 1024.0


def git_info():
    """返回 (短提交号, 是否有未提交改动)；没有 git 时返回 None。"""
    def run(*args):
        try:
            return subprocess.run(["git", "-C", str(ROOT)] + list(args),
                                  capture_output=True, text=True,
                                  encoding="utf-8", errors="replace").stdout.strip()
        except Exception:
            return ""

    commit = run("rev-parse", "--short", "HEAD")
    return (commit, bool(run("status", "--porcelain"))) if commit else None


def collect():
    """遍历项目文件。返回 (相对路径列表, 被排除项统计 {名称: 个数})。"""
    files, skipped = [], {}

    def note(key):
        skipped[key] = skipped.get(key, 0) + 1

    for dirpath, dirnames, filenames in os.walk(str(ROOT)):
        here = Path(dirpath)
        keep = []
        for d in dirnames:
            if ((here / d).relative_to(ROOT).as_posix() in EXACT or d in SKIP_DIRS
                    or d.startswith(_TEST_LEFTOVERS)):
                note(d)
            else:
                keep.append(d)
        dirnames[:] = keep
        for f in filenames:
            rel = (here / f).relative_to(ROOT)
            if rel.as_posix() in EXACT:
                note(rel.as_posix())
            elif any(fnmatch.fnmatch(f, pat) for pat in SKIP_FILES):
                note("*." + f.rsplit(".", 1)[-1] if "." in f else f)
            else:
                files.append(rel)
    files.sort(key=lambda p: p.as_posix())
    return files, skipped


def local_secrets():
    """取出本机 config.json 里的密钥与口令，用来确认它们没有混进发布副本。"""
    try:
        cfg = json.loads((ROOT / "backend/config.json").read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []

    def walk(node):
        if not isinstance(node, dict):
            return
        for k, v in node.items():
            if isinstance(v, dict):
                walk(v)
            elif isinstance(v, str) and len(v) >= 8 and any(
                    w in k.lower() for w in ("key", "secret", "password", "passwd")):
                out.append((k, v))
    walk(cfg)
    return out


def leaked_secrets(target: Path, files):
    secrets = local_secrets()
    hits = []
    for rel in files:
        path = Path(target) / rel
        if path.suffix.lower() in BINARY or path.stat().st_size > 8 * 1024 * 1024:
            continue
        data = path.read_bytes()
        hits += ["%s 含有本机 %s" % (Path(rel).as_posix(), name)
                 for name, value in secrets if value.encode("utf-8") in data]
    return hits


def verify(target: Path):
    problems = ["缺少 " + r for r in REQUIRED if not (target / r).is_file()]
    if not list((target / "wheels").glob("*.whl")):
        problems.append("wheels/ 下没有离线依赖包")
    for p in target.rglob("*"):
        rel = p.relative_to(target).as_posix()
        if p.is_dir() and p.name in {".git", "__pycache__", "data", "backups", "logs"}:
            problems.append("混入目录 " + rel)
        elif p.is_file() and (p.name == "config.json" or p.suffix.lower() in
                              {".log", ".db", ".pyc", ".pyo"}):
            problems.append("混入文件 " + rel)
    return problems


def manifest_text(ver, manifest, git) -> str:
    src = str(ROOT)
    if git:
        src += "（git 提交 %s，%s）" % (git[0], "含未提交的改动" if git[1] else "工作区干净")
    return "\n".join([
        "Nebula IPAM v%s 发布副本" % ver,
        MARK,
        "生成时间：%s" % manifest["built_at"],
        "来源：%s" % src,
        "文件数：%d    总大小：%s" % (manifest["file_count"], human(manifest["total_size"])),
        "",
        "升级说明：",
        notes_text(manifest) or "  （README「更新记录」里没有这个版本的条目）",
        "",
        "部署到其他电脑：",
        "  1. 目标机安装 64 位 Python 3.10 ~ 3.15 任意版本（安装时勾选 Add python.exe to PATH）",
        "  2. 把整个文件夹拷贝过去，双击 start.bat；首次运行自动离线安装依赖，无需联网",
        "  3. 浏览器访问 http://<目标机IP>:8765，初始账号 admin / Admin@123，首次登录强制修改密码",
        "",
        "升级已经在运行的旧版本（v1.15.2 及以上）：",
        "  在项目目录运行 python tools/make_upgrade.py 生成升级包（或把整个文件夹压缩成一个 zip），",
        "  在旧版本的「系统设置 → 版本升级」里上传，按提示确认即可；",
        "  数据库、配置与备份原样保留，不需要导出再导入（版本号、升级说明和文件校验值见 release.json）。",
        "",
        "本副本是全新环境：不含数据库与密钥（backend/data、backend/config.json 均未打包），",
        "所有登记信息从零开始。日常操作说明见 docs/操作手册.docx。",
        "",
    ])


def main():
    for stream in (sys.stdout, sys.stderr):  # 控制台编码装不下的字符不至于让脚本中断
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass

    ap = argparse.ArgumentParser(description="生成 IPAM 发布副本")
    ap.add_argument("-f", "--force", action="store_true",
                    help="目标版本目录已存在且不是本脚本生成时，强制覆盖")
    ap.add_argument("--out", default=str(ROOT.parent / "版本"),
                    help="输出根目录（默认：项目同级的 版本/）")
    ap.add_argument("--sign-key", default=os.environ.get("IPAM_RELEASE_SIGN_KEY", ""),
                    help="Ed25519 私钥 PEM 路径；也可用环境变量 IPAM_RELEASE_SIGN_KEY")
    ap.add_argument("--key-id", default=os.environ.get("IPAM_RELEASE_KEY_ID", ""),
                    help="签名密钥标识，可选")
    args = ap.parse_args()

    out_root = Path(args.out).resolve()
    if ROOT in out_root.parents:
        sys.exit("输出目录不能放在项目目录内部：%s" % out_root)
    ver = detect_version()
    target = out_root / ROOT.name / ("v" + ver)

    if target.exists():
        marker = target / NOTES_FILE
        generated = marker.is_file() and MARK in marker.read_text(encoding="utf-8")
        if not generated and not args.force:
            sys.exit("目标目录已存在且不是本脚本生成的，未覆盖：%s\n确认可以覆盖请加 -f" % target)
        shutil.rmtree(str(target))
    target.mkdir(parents=True)

    files, skipped = collect()
    for rel in files:
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(ROOT / rel), str(dst))
    git = git_info()

    # 机器可读的发布清单：在线升级时读版本号、升级说明，并逐个文件核对 SHA-256
    summary, notes = read_release_notes(ver)
    manifest = build_manifest(ver, file_entries(target, files), summary, notes,
                              git[0] if git else "")
    if args.sign_key:
        try:
            manifest = sign_manifest(manifest, args.sign_key, args.key_id)
        except Exception as e:
            shutil.rmtree(str(target), ignore_errors=True)
            sys.exit("签名失败，输出目录已删除：%s" % e)
    (target / MANIFEST).write_text(manifest_json(manifest), encoding="utf-8")
    with open(str(target / NOTES_FILE), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(manifest_text(ver, manifest, git))
    if not notes:
        print("[警告] README「更新记录」里没有 v%s 的条目，升级包将不附带升级说明" % ver)

    problems = verify(target) + leaked_secrets(target, files)
    if problems:
        shutil.rmtree(str(target), ignore_errors=True)
        print("发布副本自检未通过，输出目录已删除：")
        for p in problems:
            print("  - " + p)
        sys.exit(1)

    total = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
    print("发布副本已生成：%s" % target)
    print("  版本：v%s%s" % (ver, "（git %s，%s）" % (
        git[0], "含未提交的改动" if git[1] else "工作区干净") if git else ""))
    print("  文件：%d 个，共 %s（含 %s、%s）" % (
        len(files) + 2, human(total), NOTES_FILE, MANIFEST))
    print("  升级说明：%d 条    签名：%s" % (
        len(notes), "Ed25519 已签名" if manifest.get("signature") else "未签名"))
    if skipped:
        print("  已排除：" + "、".join("%s×%d" % (k, v) if v > 1 else k
                                     for k, v in skipped.items()))
    print("  自检：必需文件齐全 / 不含运行数据 / 未混入本机密钥")
    print("把该目录打包拷到目标机，双击 start.bat 即可；升级旧版本用 tools/make_upgrade.py 生成升级包，"
          "或把整个目录压成 zip 上传。")


if __name__ == "__main__":
    main()
