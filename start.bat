@echo off
chcp 65001 >nul
title 题库管理系统 - 启动中...

echo ========================================
echo   题库管理系统 - 一键启动
echo ========================================
echo.
echo 需要 Python 3.12 与 Node.js 20 已在 PATH 中（只用于本机运行）。
echo 首次启动会让你设置管理员口令（至少 16 个 ASCII 字符）。
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
set "QB_EXIT=%errorlevel%"

if not "%QB_EXIT%"=="0" (
    echo.
    echo [错误] 启动失败，请查看上方的提示；日志在 .run\ 目录。
    pause
    exit /b %QB_EXIT%
)

echo.
echo 已启动：http://127.0.0.1:3000   （关闭本窗口不会停止服务，停止请运行 stop.ps1）
pause
