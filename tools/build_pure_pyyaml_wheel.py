# -*- coding: utf-8 -*-
"""从官方 sdist 构建 pyyaml 纯 Python wheel（py3-none-any）。

背景:PyYAML 6.0.3 未发布 Python 3.15 的二进制 wheel,目标离线机又无 MSVC;
PyYAML 的 C 扩展只是加速器(纯 Python 完全可用,netmiko 场景无感),
故构建去掉扩展的通用 wheel,任何 Python>=3.8 可直接安装。
"""
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
WORK = Path(tempfile.mkdtemp(prefix="pyyaml_pure_"))
WHEELS_DIR = Path(r"D:\工作区\ipam\wheels")
WHEELS_DIR.mkdir(exist_ok=True)

# 1) 直接从 PyPI JSON API 下载 sdist(绕过 pip 的构建隔离元数据准备)
import json
import urllib.request

meta = json.loads(urllib.request.urlopen(
    "https://pypi.org/pypi/pyyaml/6.0.3/json", timeout=30).read())
sdist_url = next(u["url"] for u in meta["urls"] if u["packagetype"] == "sdist")
sdist = WORK / "pyyaml-6.0.3.tar.gz"
sdist.write_bytes(urllib.request.urlopen(sdist_url, timeout=60).read())
print("[0] sdist 已下载:", sdist_url.rsplit("/", 1)[-1])
subprocess.run(["tar", "-xf", sdist.name], cwd=WORK, check=True)
src = next(WORK.glob("pyyaml-6.0.3/"))

# 2) 禁用 C 扩充:setup() 调用内的 ext_modules=[...] 整块置空(括号深度感知)
setup_py = src / "setup.py"
lines = setup_py.read_text(encoding="utf-8").splitlines(keepends=True)
out, i, patched = [], 0, False
while i < len(lines):
    line = lines[i]
    stripped = line.strip()
    if stripped.startswith("ext_modules=[") and not patched:
        depth = 0
        j = i
        while j < len(lines):
            depth += lines[j].count("[") + lines[j].count("(") \
                     - lines[j].count("]") - lines[j].count(")")
            if j > i and depth <= 0:
                break
            j += 1
        indent = line[:len(line) - len(line.lstrip())]
        out.append(indent + "ext_modules=[],  # patched: pure-python wheel\n")
        i = j + 1
        patched = True
        continue
    out.append(line)
    i += 1
assert patched, "未找到 ext_modules 定义"
setup_py.write_text("".join(out), encoding="utf-8")
print("[1] setup.py 已补丁:ext_modules 整块置空")

# 3) 构建 wheel(不用构建隔离,避免隔离环境重装 cython)
subprocess.run([sys.executable, "-m", "pip", "wheel", ".",
                "--no-deps", "--no-build-isolation",
                "-w", str(WHEELS_DIR)], cwd=src, check=True)

# 4) 校验:wheel 为纯 Python 且可 import(只认 py3-none-any,wheels/ 里可能
#    已有同版本的官方平台 wheel,glob 会撞名)
whl = WHEELS_DIR / "PyYAML-6.0.3-py3-none-any.whl"
assert whl.exists(), "未生成 py3-none-any wheel"
names = zipfile.ZipFile(whl).namelist()
assert not any(n.endswith((".pyd", ".so")) for n in names), "发现二进制扩展!"
assert whl.name.lower() == "pyyaml-6.0.3-py3-none-any.whl", "wheel 标签不是 py3-none-any: " + whl.name
probe = WORK / "probe"
zipfile.ZipFile(whl).extractall(probe)
import_test = subprocess.run(
    [sys.executable, "-c",
     "import sys;sys.path.insert(0, r'%s');"
     "import yaml;print('yaml', yaml.__version__, yaml.safe_load('[1,2,{a: b}]'))" % probe],
    capture_output=True, text=True)
print("[2] wheel:", whl.name)
print("[3] 内容纯Python: 是 | import 自检:", import_test.stdout.strip() or import_test.stderr[-200:])
