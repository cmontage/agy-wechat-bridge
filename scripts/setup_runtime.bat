@echo off
chcp 65001 >nul
title Antigravity WeChat Bridge - 环境配置向导

echo ========================================================
echo        Antigravity WeChat Bridge 内置环境自检
echo ========================================================
echo.

set "ROOT_DIR=%~dp0.."
cd /d "%ROOT_DIR%"

if exist "%ROOT_DIR%\python\python.exe" (
    echo [状态] 已检测到独立内置 Python 环境: %ROOT_DIR%\python\python.exe
    goto :check_deps
)

echo [步骤 1/2] 正在创建内置 Python 环境至 %ROOT_DIR%\python ...
where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [错误] 系统中未找到 Python 解释器。
    echo [建议] 请安装 Python 3.10+，或解压绿色版 Python 至项目下的 python 文件夹。
    pause
    exit /b 1
)

python -m venv --system-site-packages "%ROOT_DIR%\python"
if %errorlevel% neq 0 (
    echo [错误] 创建虚拟环境失败。
    pause
    exit /b 1
)

if exist "%ROOT_DIR%\python\Scripts\python.exe" (
    copy /y "%ROOT_DIR%\python\Scripts\python.exe" "%ROOT_DIR%\python\python.exe" >nul
)
if exist "%ROOT_DIR%\python\Scripts\pythonw.exe" (
    copy /y "%ROOT_DIR%\python\Scripts\pythonw.exe" "%ROOT_DIR%\python\pythonw.exe" >nul
)

:check_deps
echo.
echo [步骤 2/2] 正在检查并安装项目核心依赖 (PySide6, wechatauto, etc.)...

set "TARGET_PY=%ROOT_DIR%\python\python.exe"

"%TARGET_PY%" -m pip install -r "%ROOT_DIR%\requirements.txt"
if %errorlevel% neq 0 (
    echo [警告] 依赖安装过程中出现部分异常，请检查网络或输出日志。
) else (
    echo [成功] 内置运行环境与依赖配置完毕！
)

echo.
echo 您现在可以直接运行 "scripts\run.bat" 查看控制台日志，或通过 packaging\build_windows.ps1 打包至 release\windows\。
echo.
pause
