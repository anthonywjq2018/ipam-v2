# -*- coding: utf-8 -*-
"""SSH 老设备兼容性测试:python test_ssh_compat.py

背景:paramiko 4.0+ 已移除 ssh-rsa(SHA-1)主机密钥与 SHA-1 系列 KEX 算法,
而现网大量华为 / H3C / 思科老交换机仅提供这些算法,握手会报
"Incompatible ssh peer (no acceptable host key)"。本项目锁定 paramiko 3.x
(requirements.txt),本测试防止运行环境被误升级后问题复发。

流程:
  1. 起两个本地 SSH 服务端,主机密钥算法都限制为 ssh-rsa
     - 端口 A:kex 不限制(默认)
     - 端口 B:kex 限制为 diffie-hellman-group14-sha1(模拟更老的设备)
  2. 用 paramiko 5.x 的客户端算法列表连接 A -> 应报 "no acceptable host key"(复现现场报错)
  3. 用当前 paramiko 3.x 默认算法连接 A、B -> 应成功认证并执行命令
  4. collector.ensure_ssh_compat() 应通过;_friendly_ssh_error 应给出可操作提示
"""
import socket
import threading

import paramiko

HOST_KEY = paramiko.RSAKey.generate(2048)
USER, PWD = "netadmin", "Test@123"


class FakeSwitch(paramiko.ServerInterface):
    def __init__(self):
        self.command = None
        self.event = threading.Event()

    def check_auth_password(self, username, password):
        return (paramiko.AUTH_SUCCESSFUL
                if (username, password) == (USER, PWD)
                else paramiko.AUTH_FAILED)

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        self.command = command.decode()
        self.event.set()
        return True


def serve(port, restrict_kex):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(5)

    def handler():
        while True:
            try:
                client, _ = sock.accept()
            except OSError:
                return
            t = paramiko.Transport(client)
            t.add_server_key(HOST_KEY)
            so = t.get_security_options()
            so.key_types = ("ssh-rsa",)          # 模拟老设备:仅 ssh-rsa 主机密钥
            if restrict_kex:
                so.kex = ("diffie-hellman-group14-sha1",)
            iface = FakeSwitch()
            try:
                t.start_server(server=iface)
            except Exception:
                continue  # 客户端算法不匹配时服务端也会报错,忽略

            def session(tr=t, sv=iface):
                chan = tr.accept(15)
                if chan is None:
                    return
                sv.event.wait(10)
                chan.send(b"Huawei Versatile Routing Platform Software\n"
                          b"VRP (R) software, Version 5.170 (S5720 V200R011)\n")
                chan.send_exit_status(0)
                chan.close()

            threading.Thread(target=session, daemon=True).start()

    threading.Thread(target=handler, daemon=True).start()
    return sock


def client_run(port):
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect("127.0.0.1", port=port, username=USER, password=PWD,
                look_for_keys=False, allow_agent=False, timeout=8)
    _, out, _ = cli.exec_command("display version")
    text = out.read().decode()
    cli.close()
    return text.strip().splitlines()[0]


PARAMIKO5_KEYS = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
                  "ecdsa-sha2-nistp521", "rsa-sha2-512", "rsa-sha2-256")

from paramiko.transport import Transport  # noqa: E402
ORIG_KEYS = Transport._preferred_keys

results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print(("  PASS  " if cond else "  FAIL  ") + name + ((" " + extra) if extra else ""))


def main():
    print("paramiko", paramiko.__version__)
    serve(22001, restrict_kex=False)
    serve(22002, restrict_kex=True)

    # —— 1. 复现 paramiko 5 客户端行为:仅 sha2 算法 → 报 no acceptable host key ——
    Transport._preferred_keys = PARAMIKO5_KEYS
    reproduced = None
    try:
        client_run(22001)
    except paramiko.SSHException as e:
        reproduced = str(e)
    finally:
        Transport._preferred_keys = ORIG_KEYS
    check("paramiko5-style client reproduces 'no acceptable host key'",
          reproduced is not None and "no acceptable host key" in reproduced, reproduced or "")

    # —— 2. 当前环境(paramiko 3.5.1)连接仅 ssh-rsa 的设备 ——
    try:
        head = client_run(22001)
        check("connect to ssh-rsa-only switch", head.startswith("Huawei"), head)
    except Exception as e:
        check("connect to ssh-rsa-only switch", False, str(e))

    # —— 3. 连接仅 group14-sha1 kex 的更老设备 ——
    try:
        head = client_run(22002)
        check("connect with legacy kex group14-sha1", head.startswith("Huawei"), head)
    except Exception as e:
        check("connect with legacy kex group14-sha1", False, str(e))

    # —— 4. collector 守卫与错误翻译 ——
    from app import collector
    try:
        collector.ensure_ssh_compat()
        check("collector.ensure_ssh_compat ok with paramiko 3.x", True)
    except Exception as e:
        check("collector.ensure_ssh_compat ok with paramiko 3.x", False, str(e))

    friendly = collector._friendly_ssh_error(
        paramiko.SSHException("Incompatible ssh peer (no acceptable host key)"))
    check("friendly error translated",
          "public-key local create rsa" in str(friendly), str(friendly)[:80])

    import netmiko
    check("netmiko still imports", hasattr(netmiko, "ConnectHandler"), netmiko.__version__)

    print()
    failed = [n for n, ok in results if not ok]
    if failed:
        print("FAILED:", failed)
        raise SystemExit(1)
    print("SSH COMPAT TESTS PASSED")


if __name__ == "__main__":
    main()
