@echo off
rem Build a clean release copy of this project for deploying to other computers.
rem Output: the version folder next to this project folder. See tools\make_release.py.
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] python not found, please install Python 3.10+ first
    pause
    exit /b 1
)
python tools\make_release.py
echo.
pause
