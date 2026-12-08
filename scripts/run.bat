@echo off
chcp 65001 >nul
title Antigravity WeChat Bridge
set "ROOT_DIR=%~dp0.."
cd /d "%ROOT_DIR%"

set PYTHONIOENCODING=utf-8

if exist "%ROOT_DIR%\python\python.exe" (
    "%ROOT_DIR%\python\python.exe" -u "%ROOT_DIR%\src\app.py" %*
) else (
    python -u "%ROOT_DIR%\src\app.py" %*
)

if errorlevel 1 (
    echo.
    echo [Error] Application exited with code %errorlevel%
    pause
)
