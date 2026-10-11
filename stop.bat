@echo off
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
