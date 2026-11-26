#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BACKEND_DIR="$SCRIPT_DIR/backend"
FRONTEND_DIR="$SCRIPT_DIR/frontend"

echo "========================================"
echo "  题库管理系统 - 一键启动"
echo "========================================"
echo ""

# 检查 Python
if ! command -v python3 &> /dev/null; then
    echo "[错误] 未找到 Python3，请先安装 Python 3.10+"
    exit 1
fi
echo "[√] Python3 已找到"

# 检查 Node.js
if ! command -v node &> /dev/null; then
    echo "[错误] 未找到 Node.js，请先安装 Node.js 18+"
    exit 1
fi
echo "[√] Node.js 已找到"

# 后端安装依赖
echo ""
echo "[1/4] 安装后端依赖..."
cd "$BACKEND_DIR"
if [ ! -d "venv" ]; then
    python3 -m venv venv
fi
source venv/bin/activate
pip install -r requirements.txt -q

# 创建必要目录
mkdir -p uploads backups data

# 前端安装依赖
echo ""
echo "[2/4] 安装前端依赖..."
cd "$FRONTEND_DIR"
npm install --silent 2>/dev/null || npm install

# 启动后端
echo ""
echo "[3/4] 启动后端服务 (http://localhost:8000)..."
cd "$BACKEND_DIR"
source venv/bin/activate
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000 &
BACKEND_PID=$!
echo "    后端 PID: $BACKEND_PID"

# 等待后端就绪
sleep 3

# 启动前端
echo ""
echo "[4/4] 启动前端服务 (http://localhost:3000)..."
cd "$FRONTEND_DIR"
npm run dev &
FRONTEND_PID=$!
echo "    前端 PID: $FRONTEND_PID"

echo ""
echo "========================================"
echo "  启动完成！"
echo "  后端:  http://localhost:8000"
echo "  API文档: http://localhost:8000/docs"
echo "  前端:  http://localhost:3000"
echo "========================================"
echo ""
echo "按 Ctrl+C 停止所有服务"

# 捕获退出信号，清理子进程
cleanup() {
    echo ""
    echo "正在停止服务..."
    kill $BACKEND_PID 2>/dev/null
    kill $FRONTEND_PID 2>/dev/null
    echo "已停止"
    exit 0
}

trap cleanup SIGINT SIGTERM

# 等待子进程
wait
