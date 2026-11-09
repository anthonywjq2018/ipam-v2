@echo off
setlocal enabledelayedexpansion
title IPAM 启动器
rem ============================================
rem  IPAM 地址管理系统 - 启动脚本
rem  固定端口 8765，可用参数覆盖：start.bat 9000
rem  离线环境：自带 wheels\ 依赖包目录时自动离线安装（无需网络）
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

for /f "delims=" %%v in ('python -c "import sys,struct;print(f'{sys.version_info[0]}.{sys.version_info[1]} {struct.calcsize(chr(80))*8}-bit')"') do echo [信息] 检测到 Python %%v（自带离线包支持 3.10~3.15 的 64 位版本）

python -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
    echo [信息] 首次运行，正在安装依赖，请稍候...
    if exist "%~dp0wheels\*.whl" (
        echo [信息] 检测到离线依赖包目录 wheels\，使用离线安装（无需网络）
        python -m pip install --no-index --find-links "%~dp0wheels" -r requirements.txt --quiet
    ) else (
        python -m pip install -r requirements.txt --quiet
    )
    if errorlevel 1 (
        echo [错误] 依赖安装失败。请核对上方显示的 Python 版本与位数：
        echo        自带 wheels\ 支持 Python 3.10~3.15 的 64 位版本（64-bit），
        echo        若显示 32-bit 或更老版本，请安装 64 位 Python 3.10+ 后重试；
        echo        有网络的环境也可删除 wheels\ 目录改为在线安装。
        pause
        exit /b 1
    )
)

rem ---- 选择监听地址 ----
:askhost
echo.
echo [信息] 本机网卡 IPv4 地址：
echo   [0] 0.0.0.0   （监听全部网卡，默认）
set /a IDX=0
for /f "usebackq delims=" %%i in (`python -c "import socket;[print(i) for i in socket.gethostbyname_ex(socket.gethostname())[2]]"`) do (
    set /a IDX+=1
    set "IP_!IDX!=%%i"
    echo   [!IDX!] %%i
)
set "HOSTCHOICE="
set /p "HOSTCHOICE=请输入编号并回车（直接回车=0，监听全部）: "
if not defined HOSTCHOICE set "HOSTCHOICE=0"
echo(!HOSTCHOICE!|findstr /r "^[0-9][0-9]*$" >nul || goto badhost
if !HOSTCHOICE! GTR !IDX! goto badhost
set "BIND_HOST=0.0.0.0"
if !HOSTCHOICE! GTR 0 set "BIND_HOST=!IP_%HOSTCHOICE%!"
set "ACCESS_HOST=%BIND_HOST%"
if "%BIND_HOST%"=="0.0.0.0" set "ACCESS_HOST=localhost"
echo [信息] 监听地址：%BIND_HOST%  端口：%PORT%
goto hostok
:badhost
echo [错误] 编号无效，请输入 0 到 !IDX! 之间的数字，按任意键重选
pause >nul
goto askhost
:hostok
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

echo [信息] 正在启动 IPAM 服务，地址 %BIND_HOST% 端口 %PORT% ...
set IPAM_PORT=%PORT%
set "IPAM_HOST=%BIND_HOST%"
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
echo [完成] 服务已启动：http://%ACCESS_HOST%:%PORT%
echo        停止服务请运行 stop.bat

:end
ping -n 3 127.0.0.1 >nul
exit /b 0
