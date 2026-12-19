# -*- coding: utf-8 -*-
"""在线升级的执行器：由运行中的 IPAM 在用户确认升级后拉起，独立完成
「停服务 → 换程序文件 → 重新启动 → 新版本起不来就回滚」，只依赖标准库。

用法（由 IPAM 调用，不用手工执行）：
    python upgrade_apply.py <plan.json>

为什么要有这个独立进程：要替换的正是 IPAM 自己的程序文件，Windows 下必须先让旧进程
退出才能换；换完之后的启动、检查、失败回滚，也得有人在这个进程之外盯着。
本文件不 import IPAM 的任何模块（那些文件此刻正在被替换），所需信息全部来自 plan.json。
plan.json 的字段见 backend/app/upgrade.py 的 _build_plan()。

执行过程写入 backend/logs/upgrade.log，阶段写入 backend/data/upgrade/state.json
（新版本启动后由「版本升级」页面读出来展示）；新版本的启动输出写在
backend/data/upgrade/<id>/app.out，启动失败时取末尾几行作为失败原因。
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import traceback
import urllib.request
from datetime import datetime
from pathlib import Path

IS_WIN = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
SYNCHRONIZE = 0x00100000
PROCESS_TERMINATE = 0x0001


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Log:
    """逐行追加到日志文件；写不进去也不影响升级流程。"""

    def __init__(self, path):
        self.path = Path(path)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def __call__(self, msg):
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (_now(), msg))
        except OSError:
            pass


# ---------------------------------------------------------------- 状态文件
def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def replace_file(src, dst):
    """用临时文件换掉目标文件。IPAM 页面在升级期间每秒读一次状态和升级记录，Windows 下文件
    正被读着的时候 os.replace 会报拒绝访问——读的一方只占一瞬，稍等重试就行。"""
    for i in range(60):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == 59:
                raise
            time.sleep(0.05 if i < 20 else 0.2)        # 先密后疏，总共约 10 秒


def write_state(path, **fields):
    state = read_json(path, {}) or {}
    state.update(fields)
    tmp = "%s.%d.tmp" % (path, os.getpid())       # 临时文件名带进程号：IPAM 那边也可能同时写
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    replace_file(tmp, path)


FINAL = ("done", "rolled_back", "failed")
# 升级包根目录的说明文件：只用来读版本和校验，不是程序文件
META_FILES = {"release.json", "版本信息.txt", "upgrade.json"}


def update_history(path, upgrade_id, **fields):
    """把升级记录里对应这一条改成最终结果（值为 None 的字段不动）。
    记录是 IPAM 在用户确认升级时写的；执行到这儿是成功、回退还是失败，只有执行器知道。"""
    try:
        items = read_json(path)
        if not isinstance(items, list):
            return
        hit = False
        for item in items:
            if isinstance(item, dict) and item.get("id") == upgrade_id:
                item.update({k: v for k, v in fields.items() if v is not None})
                hit = True
        if hit:
            tmp = "%s.%d.tmp" % (path, os.getpid())
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
            replace_file(tmp, path)
    except Exception:
        pass


def tail(path, lines=12):
    """取文本文件末尾几行（给用户看的失败原因）。"""
    try:
        raw = Path(path).read_bytes()[-6000:]
    except OSError:
        return ""
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n").strip()
    return "\n".join(text.split("\n")[-lines:])


# ---------------------------------------------------------------- 进程
def _kernel32():
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    return k32, ctypes


def is_alive(pid):
    """进程是否还在。Windows 上不能用 os.kill(pid, 0) 判断——那会直接把进程结束掉。"""
    if not pid:
        return False
    if IS_WIN:
        k32, ctypes = _kernel32()
        h = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not h:
            return False                      # 打不开句柄＝进程已经不存在
        try:
            return k32.WaitForSingleObject(ctypes.c_void_p(h), 0) != 0   # 0 = WAIT_OBJECT_0 = 已退出
        finally:
            k32.CloseHandle(ctypes.c_void_p(h))
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def kill_pid(pid):
    if not pid:
        return
    if IS_WIN:
        k32, ctypes = _kernel32()
        h = k32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, int(pid))
        if not h:
            return
        try:
            k32.TerminateProcess(ctypes.c_void_p(h), 1)
            k32.WaitForSingleObject(ctypes.c_void_p(h), 10000)
        finally:
            k32.CloseHandle(ctypes.c_void_p(h))
        return
    import signal
    try:
        os.kill(int(pid), signal.SIGKILL)
    except ProcessLookupError:
        pass


def wait_exit(pid, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if not is_alive(pid):
            return True
        time.sleep(0.5)
    return not is_alive(pid)


def listening_pids(port):
    """监听该端口的进程（Windows 用 netstat 查）。"""
    if not IS_WIN:
        return []
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True,
                             timeout=30, creationflags=CREATE_NO_WINDOW).stdout
    except Exception:
        return []
    pids = set()
    for line in out.decode("mbcs", "replace").splitlines():
        parts = line.split()
        if (len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING"
                and parts[1].rsplit(":", 1)[-1] == str(port)):
            pids.add(int(parts[4]))
    return sorted(pids)


def _is_python(pid):
    """只结束 python 进程：端口若被别的程序占着，不能替用户去杀。"""
    try:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                             capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW).stdout
    except Exception:
        return False
    return "python" in out.decode("mbcs", "replace").lower()


def stop_port(port, log):
    for pid in listening_pids(port):
        if _is_python(pid):
            log("结束端口 %s 上的进程 %s" % (port, pid))
            kill_pid(pid)
    time.sleep(1)


# ---------------------------------------------------------------- 文件
def _is_preserved(rel):
    """运行数据与配置，任何情况下都不碰。"""
    r = str(rel).replace("\\", "/").lower()
    if r.split("/", 1)[0] == ".git":
        return True
    for p in ("backend/config.json", "backend/data", "backend/backups", "backend/logs"):
        if r == p or r.startswith(p + "/"):
            return True
    return False


def _make_writable(path):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def install_files(src, dst_root, files, old_dir, log):
    """把 src 下的各个文件覆盖到 dst_root；被覆盖的旧文件先存进 old_dir（回滚用）。

    逐个文件「先写临时名再改名」，中途失败就立刻把已替换的恢复回去。
    返回实际替换的相对路径列表。
    """
    installed = []
    rel = ""
    try:
        for rel in files:
            if _is_preserved(rel) or rel in META_FILES:
                continue
            src_path = Path(src) / rel
            dst = Path(dst_root) / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not src_path.is_file():
                raise FileNotFoundError("升级包里找不到 %s" % rel)
            if dst.exists():
                bak = Path(old_dir) / rel
                bak.parent.mkdir(parents=True, exist_ok=True)
                if not bak.exists():           # 同一次升级里同一个文件只留最初的那一份
                    shutil.copy2(str(dst), str(bak))
            tmp = dst.with_name(dst.name + ".upg-tmp")
            shutil.copyfile(str(src_path), str(tmp))
            last = None
            for _ in range(10):                # Windows 下文件被占用时 os.replace 会拒绝访问
                try:
                    if dst.exists():
                        _make_writable(dst)
                    os.replace(str(tmp), str(dst))
                    last = None
                    break
                except PermissionError as e:
                    last = e
                    time.sleep(0.5)
            if last is not None:
                raise last
            installed.append(rel)
    except Exception:
        log("替换 %s 失败，恢复已经替换的 %d 个文件：%s" % (
            rel, len(installed), traceback.format_exc().strip().splitlines()[-1]))
        restore_files(dst_root, old_dir, installed, log)
        raise
    return installed


def restore_files(dst_root, old_dir, installed, log=None):
    """把 install_files 换掉的文件恢复成 old_dir 里的旧文件；原来不存在的删掉。尽力而为。"""
    failed = []
    for rel in installed:
        dst = Path(dst_root) / rel
        bak = Path(old_dir) / rel
        try:
            if bak.is_file():
                if dst.exists():
                    _make_writable(dst)
                shutil.copyfile(str(bak), str(dst))
            elif dst.exists():
                _make_writable(dst)
                dst.unlink()
        except Exception as e:
            failed.append("%s（%s）" % (rel, e))
    if failed and log:
        log("以下文件没能恢复，请手工处理：" + "、".join(failed))
    return failed


def remove_files(install, rels, old_dir=None, log=None):
    """删掉升级带来的、上一版本没有的文件（回退时用）。运行数据不碰。
    给了 old_dir 就先各留一份底：这次回退若也没能启动，还能原样放回去。"""
    removed, failed = [], []
    for rel in rels or []:
        if _is_preserved(rel):
            continue
        p = Path(install) / rel
        try:
            if p.is_file():
                if old_dir:
                    bak = Path(old_dir) / rel
                    bak.parent.mkdir(parents=True, exist_ok=True)
                    if not bak.exists():
                        shutil.copy2(str(p), str(bak))
                _make_writable(p)
                p.unlink()
                removed.append(rel)
        except Exception as e:
            failed.append("%s（%s）" % (rel, e))
    if failed and log:
        log("以下文件没能删除，请手工处理：" + "、".join(failed))
    return removed


def remove_pycache(root, log):
    """清掉程序目录里的 __pycache__，免得新旧字节码混在一起。"""
    skip = {".git", "data", "backups", "logs", "wheels", ".venv", "venv"}
    removed = 0
    for dirpath, dirnames, _files in os.walk(str(root)):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for d in list(dirnames):
            if d == "__pycache__":
                shutil.rmtree(os.path.join(dirpath, d), ignore_errors=True)
                dirnames.remove(d)
                removed += 1
    if removed:
        log("已清理 %d 个 __pycache__ 目录" % removed)


# ---------------------------------------------------------------- 依赖与启动
def ensure_deps(install, python, log):
    """与 start.bat 一致：有 wheels/ 就从离线包安装依赖（已装齐时几秒钟即过）；
    没有离线包时，只有在 fastapi / uvicorn 都导入不了的情况下才联网安装。"""
    wheels = Path(install) / "wheels"
    req = Path(install) / "backend" / "requirements.txt"
    flags = CREATE_NO_WINDOW if IS_WIN else 0
    has_wheels = wheels.is_dir() and any(wheels.glob("*.whl"))

    def pip(args):
        cmd = [python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check"] + args
        return subprocess.run(cmd, capture_output=True, timeout=900, creationflags=flags)

    if has_wheels:
        if not req.is_file():
            return
        try:
            r = pip(["--no-index", "--find-links", str(wheels), "-r", str(req)])
            if r.returncode == 0:
                log("依赖检查完成（离线包）")
            else:
                # 装不上不一定是致命的：现有环境可能已经够用，交给后面的启动检查去判断
                log("依赖安装返回 %s（继续尝试启动）：%s" % (
                    r.returncode, r.stderr.decode("mbcs" if IS_WIN else "utf-8", "replace").strip()[-400:]))
        except Exception as e:
            log("依赖检查出错（继续尝试启动）：%s" % e)
        return
    try:
        ok = subprocess.run([python, "-c", "import fastapi, uvicorn"], capture_output=True,
                            timeout=60, creationflags=flags).returncode == 0
    except Exception as e:
        log("依赖检查出错（继续尝试启动）：%s" % e)
        return
    if not ok and req.is_file():
        try:
            r = pip(["-r", str(req)])
            log("联网安装依赖返回 %s" % r.returncode)
        except Exception as e:
            log("联网安装依赖出错（继续尝试启动）：%s" % e)


def start_app(plan, log):
    """把服务按升级前的地址和端口拉起来（隐藏窗口、与执行器脱离）。
    IPAM_NO_CONSOLE：让新进程的日志只写 backend/logs/ipam.log，不往控制台输出——
    这里的控制台就是 app.out，只用来接住启动阶段的报错，不能让访问日志把它撑大。
    返回新进程对象：据此能发现「刚启动就退出」，不必干等超时。直接启动失败时退回
    PowerShell Start-Process（与 start.bat 相同的做法），这时返回 None。"""
    install = Path(plan["install_dir"])
    python = plan["python"]
    backend = install / "backend"
    env = dict(os.environ)
    env["IPAM_HOST"] = plan["host"]
    env["IPAM_PORT"] = str(plan["port"])
    env["IPAM_NO_CONSOLE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    for key in ("IPAM_BIND_HOST", "IPAM_BIND_PORT"):     # 由新进程的 run.py 自己记
        env.pop(key, None)
    if not (backend / "run.py").is_file():
        log("启动失败：%s 下没有 run.py" % backend)
        return None
    out = None
    try:
        try:
            out = open(str(Path(plan["work_dir"]) / "app.out"), "ab")
        except OSError:
            pass
        kwargs = dict(cwd=str(backend), env=env, stdin=subprocess.DEVNULL,
                      stdout=out if out is not None else subprocess.DEVNULL,
                      stderr=subprocess.STDOUT if out is not None else subprocess.DEVNULL,
                      close_fds=True)
        if IS_WIN:
            # 尽量脱离本进程所属的作业对象：服务不跟着拉起它的会话一起被回收。
            # 系统不允许脱离（作业没开 BREAKAWAY_OK）时会报拒绝访问，这时按原样启动
            base = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            for flags in (base | CREATE_BREAKAWAY_FROM_JOB, base):
                try:
                    return subprocess.Popen([python, "run.py"], creationflags=flags, **kwargs)
                except OSError as e:
                    if flags == base:
                        raise
                    log("无法脱离作业对象，按原样启动（%s）" % e)
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen([python, "run.py"], **kwargs)
    except Exception as e:
        log("直接启动失败，改用 PowerShell Start-Process：%s" % e)
    finally:
        if out is not None:
            out.close()
    if not IS_WIN:
        return None
    quote = lambda s: str(s).replace("'", "''")
    ps = ("Start-Process -WindowStyle Hidden -FilePath '%s' -ArgumentList 'run.py' "
          "-WorkingDirectory '%s'" % (quote(python), quote(backend)))
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                            "-Command", ps], env=env, capture_output=True, timeout=60,
                           creationflags=CREATE_NO_WINDOW)
        if r.returncode == 0:
            return None
        log("PowerShell 启动返回 %s：%s" % (
            r.returncode, r.stderr.decode("mbcs", "replace").strip()[-300:]))
    except Exception as e:
        log("PowerShell 启动出错：%s" % e)
    return None


def health(plan, expect_version, timeout, proc=None):
    """等服务在原端口上应答，并确认跑的是预期版本。返回 (是否正常, 说明)。"""
    host = str(plan["host"])
    check_host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    url = "http://%s:%s/api/setup/status" % (check_host, plan["port"])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 不走系统代理
    out_file = Path(plan["work_dir"]) / "app.out"
    began = time.time()
    end = began + timeout
    last = ""
    while time.time() < end:
        try:
            with opener.open(urllib.request.Request(url, headers={"Cache-Control": "no-cache"}),
                             timeout=4) as r:
                data = json.loads(r.read().decode("utf-8"))
            ver = str(data.get("version") or "")
            if not expect_version or ver == expect_version:
                return True, ver
            last = "服务已启动，但版本是 %s（预期 %s）" % (ver or "未知", expect_version)
        except Exception as e:
            last = str(e)[:200]
        if proc is not None and proc.poll() is not None and time.time() - began > 3:
            why = tail(out_file) if out_file.is_file() else ""
            return False, ("新版本进程启动后即退出（退出码 %s）%s" % (
                proc.returncode, "：\n" + why if why else "（启动输出为空，详见 backend/logs/ipam.log）"))
        time.sleep(1)
    return False, last or "等待超时"


def status_info(plan):
    """读一次 /api/setup/status，取升级后要提示的几项。读不到返回空字典（不影响升级结果）。"""
    host = str(plan["host"])
    check_host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    url = "http://%s:%s/api/setup/status" % (check_host, plan["port"])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 不走系统代理
    try:
        with opener.open(urllib.request.Request(url, headers={"Cache-Control": "no-cache"}),
                         timeout=6) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return {}


def db_warnings(status):
    """服务起来了但数据库不对，比起不来更容易被忽略：单独提示。"""
    out = []
    if not status:
        return out
    if not status.get("database_ready"):
        out.append("新版本已启动，但数据库没有连上：%s" % (status.get("database_error") or "未知原因"))
    if status.get("fallback"):
        out.append("配置的是 MySQL，但新版本启动后回退成了 SQLite 运行，请检查 MySQL 连接")
    return out


# ---------------------------------------------------------------- 主流程
def run(plan, log, state):
    install = Path(plan["install_dir"])
    old_dir = Path(plan["old_dir"])
    files = list(plan["files"])
    pid = plan.get("app_pid")
    from_ver, to_ver = plan["from_version"], plan["to_version"]
    start_timeout = int(plan.get("start_timeout") or 150)
    installed = []

    # 1. 等旧进程退出。IPAM 拉起本进程后会让自己正常关闭（跑完手上的请求、收尾定时线程）
    state(stage="stopping", message="正在停止旧版本服务")
    if pid and is_alive(pid):
        if not wait_exit(pid, int(plan.get("stop_timeout") or 40)):
            log("旧进程 %s 没有自行退出，强制结束" % pid)
            kill_pid(pid)
            wait_exit(pid, 15)
    log("旧进程已退出")

    # 2. 换文件
    state(stage="installing", message="正在替换程序文件")
    try:
        installed = install_files(plan["new_dir"], install, files, old_dir, log)
    except Exception as e:
        detail = str(e)
        log("替换文件失败：%s" % detail)
        state(stage="failed", error="替换文件失败：%s" % detail, finished_at=_now())
        start_app(plan, log)
        ok, info = health(plan, from_ver, start_timeout)
        if ok:
            log("原文件已恢复，旧版本重新启动")
            state(stage="rolled_back", message="替换文件失败，已恢复原文件并重新启动旧版本",
                  finished_at=_now())
        else:
            log("旧版本重新启动后没有通过检查：%s" % info)
        return
    meta = [f for f in files if f in META_FILES]
    if meta:
        log("说明文件不安装（%s）" % "、".join(meta))
    log("已替换 %d 个文件" % len(installed))
    # 本次升级新增的文件记下来：手动回退时要把它们删掉，才等于真正回到上一版本
    added = [r for r in installed if not (old_dir / r).exists()]
    removed = remove_files(install, plan.get("remove"), old_dir, log)
    if added:
        log("其中 %d 个是新增的文件" % len(added))
    if removed:
        log("已移除 %d 个上一版本没有的文件" % len(removed))

    # 3. 依赖、启动、检查
    remove_pycache(install, log)
    state(stage="deps", message="正在检查运行依赖", installed=len(installed))
    ensure_deps(install, plan["python"], log)
    state(stage="starting", message="正在启动新版本")
    proc = start_app(plan, log)
    ok, info = health(plan, to_ver, start_timeout, proc)
    if ok:
        status = status_info(plan)
        warn = db_warnings(status)
        log("新版本 v%s 已启动并通过检查%s" % (to_ver, ("；" + "；".join(warn)) if warn else ""))
        state(stage="done", message="升级完成", finished_at=_now(),
              installed=len(installed), added=added, warnings=warn,
              db={k: status.get(k) for k in ("database_ready", "database_error",
                                             "running_storage", "fallback", "version")})
        return

    # 4. 新版本起不来：换回旧文件，重新启动旧版本
    log("新版本没有正常启动：%s" % info)
    state(stage="rolling_back", error=str(info),
          message="新版本没有正常启动，正在恢复上一版本")
    stop_port(plan["port"], log)
    restore_files(install, old_dir, installed + removed, log)
    remove_pycache(install, log)
    proc = start_app(plan, log)
    ok2, info2 = health(plan, from_ver, start_timeout, proc)
    if ok2:
        log("已恢复上一版本 v%s" % from_ver)
        state(stage="rolled_back", error=str(info), finished_at=_now(),
              message="新版本没有正常启动，已恢复上一版本并重新启动")
    else:
        log("恢复上一版本后仍没有通过检查：%s" % info2)
        state(stage="failed", finished_at=_now(),
              error="%s；恢复上一版本后：%s" % (info, info2),
              message="升级失败，且服务未能重新启动，请查看日志")


def last_resort(plan, log, state):
    """执行器自身出错时的兜底：把能恢复的都恢复，再设法把服务拉起来。"""
    install = Path(plan["install_dir"])
    old_dir = Path(plan["old_dir"])
    stop_port(plan["port"], log)
    files = sorted(p.relative_to(old_dir).as_posix() for p in old_dir.rglob("*") if p.is_file())
    if files:
        restore_files(install, old_dir, files, log)
        remove_pycache(install, log)
    start_app(plan, log)
    ok, info = health(plan, plan["from_version"], int(plan.get("start_timeout") or 150))
    if ok:
        state(stage="rolled_back", finished_at=_now(),
              message="升级执行出错，已恢复上一版本并重新启动")
    else:
        log("兜底启动后没有通过检查：%s" % info)


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    plan = read_json(argv[1])
    if not isinstance(plan, dict):
        print("plan.json 无法读取")
        return 2
    log = Log(plan["log"])

    def state(**f):
        write_state(plan["state_file"], id=plan["id"], **f)
        # 到了最终阶段，把升级记录（history.json）里这一条也改成结果
        if f.get("stage") in FINAL and plan.get("history_file"):
            update_history(plan["history_file"], plan["id"], stage=f["stage"],
                           finished_at=f.get("finished_at") or _now(), message=f.get("message"),
                           error=f.get("error"), installed=f.get("installed"),
                           added=f.get("added"), warnings=f.get("warnings"))

    log("=" * 70)
    log("开始升级：v%s → v%s（安装目录 %s）" % (
        plan["from_version"], plan["to_version"], plan["install_dir"]))
    # 这一步同时是给 IPAM 的回执：它要等到状态离开 launching 才会停掉自己。
    # 在此之前出错的话状态不变，IPAM 会判定执行器没接手，继续照常运行。
    state(stage="waiting", started_at=_now(), message="等待旧版本服务退出",
          from_version=plan["from_version"], to_version=plan["to_version"],
          backup=plan.get("backup"), by=plan.get("by"), rollback=bool(plan.get("rollback")))
    try:
        run(plan, log, state)
    except Exception as e:
        log("执行出错：\n" + traceback.format_exc())
        state(stage="failed", error=str(e), finished_at=_now(),
              message="升级执行出错：%s" % e)
        try:
            last_resort(plan, log, state)
        except Exception:
            log("兜底恢复也出错：\n" + traceback.format_exc())
        # 再兜一层：不管上面怎样，端口上没有人监听就再拉一次，不能让服务就这么停着
        try:
            if not listening_pids(plan["port"]):
                log("端口上没有服务在监听，最后再尝试启动一次")
                if start_app(plan, log) is not None and health(
                        plan, plan["from_version"], 30)[0]:
                    state(stage="rolled_back", finished_at=_now(),
                          message="升级执行出错，已恢复上一版本并重新启动")
        except Exception:
            log("最后一次启动尝试也出错：\n" + traceback.format_exc())
    log("结束。当前状态：%s" % (read_json(plan["state_file"]) or {}).get("stage"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
