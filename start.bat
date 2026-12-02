@echo off
chcp 65001 >nul
title Question Bank - launcher

echo ============================================================
echo   Question Bank System - one click start
echo ============================================================
echo.
echo   Requires Python 3.12 and Node.js 20 on PATH (local run only;
echo   Docker deployment does not need them).
echo.

if exist "%~dp0backend\.env" goto skip_first_notice
if not exist "%~dp0first-start-notice.zh.txt" goto skip_first_notice
type "%~dp0first-start-notice.zh.txt"
:skip_first_notice
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
set "QB_EXIT=%errorlevel%"

if not "%QB_EXIT%"=="0" goto launch_failed

echo.
echo   Started: http://127.0.0.1:3000
echo   Closing this window does NOT stop the services; run stop.ps1 to stop them.
pause
exit /b 0

:launch_failed
echo.
echo   [ERROR] Launch failed. See the message above; logs are in .run\
pause
exit /b %QB_EXIT%
