# -*- coding: utf-8 -*-
"""生成可上传到「系统设置 → 版本升级」的升级包（一个 zip，不用先建版本目录再手工压缩）。

用法（项目根目录）：
    python tools/make_upgrade.py
    python tools/make_upgrade.py --out DIR
    python tools/make_upgrade.py --sign-key keys/upgrade_private.pem --key-id prod-2026

输出：版本/<项目名>/ipam-v<版本号>-upgrade.zip
包内是完整的程序文件 + release.json 清单 + 《版本信息.txt》，不含数据库、config.json、
备份、日志和 git 历史；项目里有 wheels/ 时一并打包（新版本加了依赖也能离线装上）。
哪些文件算程序文件、清单怎么生成，与 make_release.py 用的是同一套规则。
"""
import argparse
import os
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_common import (ROOT, MANIFEST, NOTES_FILE, build_manifest,  # noqa: E402
                            detect_version, file_entries, manifest_json,
                            read_release_notes, sign_manifest, notes_text)
from make_release import MARK, collect, git_info, human, leaked_secrets  # noqa: E402

# 升级包至少要有这些文件，否则上传时会被拒收
REQUIRED = ("start.bat", "backend/run.py", "backend/app/main.py",
            "backend/requirements.txt", "frontend/index.html")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # 控制台编码装不下的字符不至于让脚本中断
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass

    ap = argparse.ArgumentParser(description="生成 IPAM 在线升级包")
    ap.add_argument("--out", default=str(ROOT.parent / "版本"),
                    help="输出根目录（默认：项目同级的 版本/）")
    ap.add_argument("--sign-key", default=os.environ.get("IPAM_RELEASE_SIGN_KEY", ""),
                    help="Ed25519 私钥 PEM 路径；也可用环境变量 IPAM_RELEASE_SIGN_KEY")
    ap.add_argument("--key-id", default=os.environ.get("IPAM_RELEASE_KEY_ID", ""),
                    help="签名密钥标识，可选")
    args = ap.parse_args()

    out_root = Path(args.out).resolve()
    if ROOT in out_root.parents:
        print("输出目录不能放在项目目录内部：%s" % out_root)
        return 1
    ver = detect_version()
    files, skipped = collect()
    missing = [p for p in REQUIRED if Path(p) not in files]
    if missing:
        print("升级包缺少必需文件：" + "、".join(missing))
        return 1
    if not any(p.as_posix().startswith("wheels/") for p in files):
        print("[提示] 项目里没有 wheels/ 离线依赖包，升级包不含离线依赖")

    git = git_info()
    summary, notes = read_release_notes(ver)
    entries = file_entries(ROOT, files)
    manifest = build_manifest(ver, entries, summary, notes, git[0] if git else "")
    if args.sign_key:
        try:
            manifest = sign_manifest(manifest, args.sign_key, args.key_id)
        except Exception as e:
            print("签名失败：%s" % e)
            return 1

    out_dir = out_root / ROOT.name
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / ("ipam-v%s-upgrade.zip" % ver)
    tmp_path = zip_path.with_suffix(".zip.tmp")
    prefix = "ipam-v%s/" % ver
    problems = leaked_secrets(ROOT, files)
    if problems:
        print("自检未通过，没有生成升级包：")
        for p in problems:
            print("  - " + p)
        return 1
    try:
        with zipfile.ZipFile(str(tmp_path), "w", zipfile.ZIP_DEFLATED,
                             compresslevel=6) as zf:
            for rel in files:
                zf.write(str(ROOT / rel), prefix + rel.as_posix())
            zf.writestr(prefix + MANIFEST, manifest_json(manifest))
            zf.writestr(prefix + NOTES_FILE,
                        "Nebula IPAM v%s 升级包\n%s\n升级说明：\n%s\n"
                        % (ver, MARK, notes_text(manifest)))
        os.replace(str(tmp_path), str(zip_path))
    except Exception as e:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        print("生成升级包失败：%s" % e)
        return 1

    print("升级包已生成：%s" % zip_path)
    print("  版本：v%s%s" % (ver, "（git %s，%s）" % (
        git[0], "含未提交的改动" if git[1] else "工作区干净") if git else ""))
    print("  文件：%d 个（源文件 %s，升级包 %.1f MB）"
          % (len(files) + 2, human(sum(e["size"] for e in entries)),
             zip_path.stat().st_size / 1024.0 / 1024.0))
    print("  升级说明：%d 条    签名：%s" % (
        len(notes), "Ed25519 已签名" if manifest.get("signature") else "未签名"))
    if skipped:
        print("  已排除：" + "、".join("%s×%d" % (k, v) if v > 1 else k
                                     for k, v in skipped.items()))
    print("把该 zip 上传到目标机的「系统设置 → 版本升级」即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
