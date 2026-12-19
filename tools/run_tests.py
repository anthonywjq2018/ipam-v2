# -*- coding: utf-8 -*-
"""在临时目录的副本里跑全部测试，不碰正式环境。

为什么需要它：测试脚本会改写 backend/config.json（定时采集、巡检、主机检测等配置），
并且启动时会按真实配置连接正式库、对启用的交换机执行启动采集。直接在项目目录里跑，
会干扰正在运行的正式服务。本脚本把 backend/、frontend/ 与 tools/ 复制到临时目录，在副本里执行。

用法（项目根目录）：
    python tools/run_tests.py                 # 跑全部
    python tools/run_tests.py test_parser.py  # 只跑指定的
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT = ["test_parser.py", "test_offline.py", "test_restore_file.py",
           "test_startup_collect.py", "test_ssh_compat.py", "test_upgrade.py",
           "test_migrations.py", "test_rbac.py"]
# 测试脚本的临时目录一律用 tempfile；这个模式只是防止沙箱环境退回项目内时留下残余
IGNORE = shutil.ignore_patterns("__pycache__", "data", "config.json", "backups",
                                "logs", "*.log", "*.db", "_ipam_upgrade_test*",
                                "_ipam_migration_test*", "_ipam_rbac_test*")


def main(argv):
    names = argv or DEFAULT
    # 某些 Windows 沙箱会给 tempfile.mkdtemp 创建 0700 ACL，导致副本内无法再建子目录；
    # 探测不可用时退到项目同级的普通目录（结束会递归清理）。
    tmp = None
    candidate = None
    try:
        candidate = tempfile.mkdtemp(prefix="ipam_test_")
        probe = os.path.join(candidate, "_probe")
        os.mkdir(probe)
        os.rmdir(probe)
        tmp = candidate
    except Exception:
        if candidate:
            shutil.rmtree(candidate, ignore_errors=True)
        tmp = os.path.join(os.path.dirname(ROOT), ".ipam_test_tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
    failed = []
    try:
        # tools/ 也要带上：test_upgrade.py 的端到端用例要从安装目录结构里找执行器
        for part in ("backend", "frontend", "tools"):
            shutil.copytree(os.path.join(ROOT, part), os.path.join(tmp, part),
                            ignore=IGNORE)
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        for name in names:
            print("=" * 24, name, "=" * 24, flush=True)
            r = subprocess.run([sys.executable, name],
                               cwd=os.path.join(tmp, "backend"), env=env)
            if r.returncode != 0:
                failed.append(name)
    finally:
        # Windows 下仍被占用的文件删不掉也不影响结果，留着由系统清理
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if failed:
        print("FAILED:", len(failed), failed)
        return 1
    print("ALL TESTS PASSED (%d files)" % len(names))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
