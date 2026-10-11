# -*- coding: utf-8 -*-
"""生成 IPAM 启动/停止脚本（GBK + CRLF，CMD 原生兼容）。

用法：python tools/gen_bat.py   （在项目根目录运行，或任意目录，输出固定到项目根）
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

START_BAT = r"""@echo off
setlocal enabledelayedexpansion
title IPAM 启动器
rem ============================================
rem  IPAM 地址管理系统 - 启动脚本
rem  固定端口 8765，可用参数覆盖：start.bat 9000
rem ============================================

set PORT=8765
if not "%~1"=="" set PORT=%~1

cd /d "%~dp0backend"
if errorlevel 1 (
    echo [错误] 未找到 backend 目录
    pause
    exit /b 1
)

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 python，请先安装 Python 3.10 或更高版本
    pause
    exit /b 1
)

python -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
    echo [信息] 首次运行，正在安装依赖，请稍候...
    python -m pip install -r requirements.txt --quiet
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络后重试
        pause
        exit /b 1
    )
)

set FOUND=
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /c:":%PORT% " ^| findstr /c:"LISTENING"') do set FOUND=%%a

if defined FOUND (
    echo [警告] 端口 %PORT% 已被占用（PID=%FOUND%）
    tasklist /fi "PID eq %FOUND%" 2>nul | findstr /i "python" >nul
    if not errorlevel 1 (
        echo [信息] 检测到旧的 IPAM 服务，正在停止...
        taskkill /f /pid %FOUND% >nul 2>nul
        ping -n 3 127.0.0.1 >nul
    ) else (
        echo [错误] 端口被其他程序占用，请换一个端口运行：start.bat 9000
        pause
        exit /b 1
    )
)

echo [信息] 正在启动 IPAM 服务，端口 %PORT% ...
set IPAM_PORT=%PORT%
powershell -NoProfile -Command "Start-Process -WindowStyle Hidden -FilePath python -ArgumentList 'run.py' -WorkingDirectory '%~dp0backend'"

echo [信息] 等待服务就绪...
set /a TRIES=0

:waitloop
set READY=
for /f "tokens=5" %%b in ('netstat -ano ^| findstr /c:":%PORT% " ^| findstr /c:"LISTENING"') do set READY=1
if defined READY goto :open
set /a TRIES+=1
if !TRIES! LSS 20 (
    ping -n 2 127.0.0.1 >nul
    goto :waitloop
)
echo [警告] 服务启动较慢，请稍后手动访问 http://localhost:%PORT%
goto :end

:open
start "" http://localhost:%PORT%
echo [完成] 服务已启动：http://localhost:%PORT%
echo        停止服务请运行 stop.bat

:end
ping -n 6 127.0.0.1 >nul
exit /b 0
"""

STOP_BAT = r"""@echo off
setlocal
title IPAM 停止器
rem ============================================
rem  IPAM 地址管理系统 - 停止脚本
rem  固定端口 8765，可用参数覆盖：stop.bat 9000
rem ============================================

set PORT=8765
if not "%~1"=="" set PORT=%~1

set FOUND=
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /c:":%PORT% " ^| findstr /c:"LISTENING"') do set FOUND=%%a

if not defined FOUND (
    echo [信息] 端口 %PORT% 上没有运行中的服务
    ping -n 4 127.0.0.1 >nul
    exit /b 0
)

echo [信息] 正在停止服务（PID=%FOUND%）...
taskkill /f /pid %FOUND% >nul 2>nul
if errorlevel 1 (
    echo [错误] 停止失败，请手动执行：taskkill /f /pid %FOUND%
    pause
    exit /b 1
)
echo [完成] 服务已停止
ping -n 4 127.0.0.1 >nul
exit /b 0
"""


def main():
    for name, content in (("start.bat", START_BAT), ("stop.bat", STOP_BAT)):
        path = os.path.join(ROOT, name)
        # GBK + CRLF：CMD 原生编码，避免中文乱码
        data = content.replace("\n", "\r\n").encode("gbk")
        with open(path, "wb") as f:
            f.write(data)
        print("OK  %s  (%d bytes)" % (path, len(data)))
    print("done")


if __name__ == "__main__":
    main()
