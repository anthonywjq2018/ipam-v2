# -*- coding: utf-8 -*-
"""生成 Windows 64 位离线依赖包目录 wheels/（Python 3.10 ~ 3.15）。

用法（项目根目录，能访问 PyPI 即可；CI/发布机、Windows / Linux / macOS 均可）：
    python tools/build_offline_wheels.py
    python tools/build_offline_wheels.py --out wheels --versions 3.10,3.11,3.12,3.13,3.14,3.15

步骤：
1. 从 PyPI 取 PyYAML 最新源码包，去掉 C 扩展后打一个纯 Python 的
   py3-none-any wheel 放进输出目录（官方对新版 Python 的二进制包发布滞后时兜底）；
2. 对每个目标 Python 版本执行 pip download，只取 win_amd64 预编译 wheel；
3. 输出去重后的 wheel 统计。

生成的 wheels/ 不入 git（本地离线部署、GitHub Actions 发布时临时生成并塞进 Release 资产）。
"""
import argparse
import json
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQ = ROOT / "backend" / "requirements.txt"


def build_pure_pyyaml(out_dir: Path) -> Path:
    """把 PyYAML 最新版打成纯 Python wheel（py3-none-any），任意 CPython 版本可装。"""
    meta = json.loads(urllib.request.urlopen(
        "https://pypi.org/pypi/pyyaml/json", timeout=60).read())
    ver = meta["info"]["version"]
    existing = next(out_dir.glob(f"*yyaml-{ver}-py3-none-any.whl"), None)
    if existing:
        return existing
    sdist_url = next(u["url"] for u in meta["urls"] if u["packagetype"] == "sdist")
    with tempfile.TemporaryDirectory(prefix="pyyaml_pure_") as tmp:
        tmp = Path(tmp)
        sdist = tmp / "pyyaml.tar.gz"
        sdist.write_bytes(urllib.request.urlopen(sdist_url, timeout=120).read())
        with tarfile.open(sdist) as tf:
            tf.extractall(tmp, filter="data")
        src = next(p for p in tmp.iterdir() if p.is_dir() and p.name.lower().startswith("pyyaml-"))
        setup_py = src / "setup.py"
        lines = setup_py.read_text(encoding="utf-8").splitlines(keepends=True)
        out, i, patched = [], 0, False
        while i < len(lines):
            line = lines[i]
            if line.strip().startswith("ext_modules=[") and not patched:
                depth, j = 0, i
                while j < len(lines):
                    depth += (lines[j].count("[") + lines[j].count("(")
                              - lines[j].count("]") - lines[j].count(")"))
                    if j > i and depth <= 0:
                        break
                    j += 1
                indent = line[: len(line) - len(line.lstrip())]
                out.append(indent + "ext_modules=[],  # patched: pure-python wheel\n")
                i = j + 1
                patched = True
                continue
            out.append(line)
            i += 1
        if not patched:
            raise SystemExit("未在 PyYAML setup.py 中找到 ext_modules 定义")
        setup_py.write_text("".join(out), encoding="utf-8")
        subprocess.run(
            [sys.executable, "-m", "pip", "wheel", ".", "--no-deps",
             "--no-build-isolation", "-w", str(out_dir)],
            cwd=str(src), check=True)
    whl = next(out_dir.glob(f"*yyaml-{ver}-py3-none-any.whl"), None)
    if whl is None:
        raise SystemExit("纯 Python PyYAML wheel 构建失败")
    names = zipfile.ZipFile(whl).namelist()
    if any(n.endswith((".pyd", ".so")) for n in names):
        raise SystemExit("PyYAML wheel 仍含二进制扩展：%s" % whl.name)
    return whl


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass

    ap = argparse.ArgumentParser(description="生成 Windows 64 位离线依赖 wheels/")
    ap.add_argument("--out", default=str(ROOT / "wheels"),
                    help="输出目录（默认项目根目录下 wheels/）")
    ap.add_argument("--versions", default="3.10,3.11,3.12,3.13,3.14,3.15",
                    help="目标 CPython 版本，逗号分隔")
    args = ap.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    versions = [v.strip() for v in args.versions.split(",") if v.strip()]
    if not versions:
        raise SystemExit("--versions 不能为空")

    pure = build_pure_pyyaml(out)
    print("[wheels] PyYAML 纯 Python wheel：%s" % pure.name)

    for ver in versions:
        print("[wheels] 下载 Python %s · win_amd64 依赖……" % ver)
        cmd = [
            sys.executable, "-m", "pip", "download", "-r", str(REQ),
            "-d", str(out),
            "--only-binary=:all:",
            "--python-version", ver,
            "--platform", "win_amd64",
            "--implementation", "cp",
            "--find-links", str(out),
            "--progress-bar", "off",
            "--disable-pip-version-check",
        ]
        subprocess.run(cmd, cwd=str(ROOT), check=True)

    files = sorted(out.glob("*.whl"))
    total = sum(p.stat().st_size for p in files)
    print("[wheels] 完成：%d 个 wheel，共 %.1f MB，目录：%s"
          % (len(files), total / 1024.0 / 1024.0, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
