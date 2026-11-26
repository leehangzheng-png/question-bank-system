@echo off
chcp 65001 >nul
title 题库管理系统 - 启动中...

echo ========================================
echo   题库管理系统 - 一键启动
echo ========================================
echo.

:: 检查 Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [错误] 未找到 Python, 请先安装 Python 3.10+
    pause
    exit /b 1
)
echo [√] Python 已找到

:: 检查 Node.js
node --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [错误] 未找到 Node.js, 请先安装 Node.js 18+
    pause
    exit /b 1
)
echo [√] Node.js 已找到

:: 后端安装依赖
echo.
echo [1/4] 安装后端依赖...
cd /d "%~dp0backend"
if not exist "venv" (
    python -m venv venv
)
call venv\Scripts\activate.bat
pip install -r requirements.txt -q

:: 创建必要目录
if not exist "uploads" mkdir uploads
if not exist "backups" mkdir backups
if not exist "data" mkdir data

:: 前端安装依赖
echo.
echo [2/4] 安装前端依赖...
cd /d "%~dp0frontend"
call npm install --silent 2>nul

:: 启动后端
echo.
echo [3/4] 启动后端服务 (http://localhost:8000)...
cd /d "%~dp0backend"
call venv\Scripts\activate.bat
start "题库后端" cmd /c "title 题库后端-8000 && uvicorn app.main:app --reload --host 127.0.0.1 --port 8000"

:: 等待后端就绪
echo    等待后端启动...
timeout /t 3 /nobreak >nul

:: 启动前端
echo.
echo [4/4] 启动前端服务 (http://localhost:3000)...
cd /d "%~dp0frontend"
start "题库前端" cmd /c "title 题库前端-3000 && npm run dev"

echo.
echo ========================================
echo   启动完成！
echo   后端:  http://localhost:8000
echo   API文档: http://localhost:8000/docs
echo   前端:  http://localhost:3000
echo ========================================
echo.
echo 关闭此窗口不会停止服务。
echo 请手动关闭"题库后端"和"题库前端"窗口。

pause
