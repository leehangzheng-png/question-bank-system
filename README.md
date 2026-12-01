# 题库管理系统

[![CI](https://github.com/leehangzheng-png/question-bank-system/actions/workflows/ci.yml/badge.svg)](https://github.com/leehangzheng-png/question-bank-system/actions/workflows/ci.yml)

一个自托管的题库管理与答题练习系统：题目 CRUD、科目树、标签、AI 辅助录入、题库包导入导出、组卷、练习与错题本、统计、分享和备份恢复。

> 当前定位是 **Windows / SQLite 本机优先**，也提供 Docker 与 MySQL 配置入口。首次启动必须显式设置管理员口令，项目不提供默认口令。

## 功能

- 题库：五种题型、题目图片、公式、答案状态、批量编辑与删除
- 分类：科目树、章节、标签治理
- 导入导出：CSV / Excel / JSON / Word / PDF、题库包、试卷导出
- 练习：随机 / 顺序 / 错题重做、章节多选、提前结算、手动错题本
- 统计：题型、难度、科目、知识点与章节 Top 10
- 分享：题目链接与收藏夹只读分享，可设密码和有效期
- 运维：备份与恢复、维护闸门、导入批次、可观测日志

## 技术栈

| 层 | 技术 |
|---|---|
| 后端 | FastAPI、SQLAlchemy 2、Alembic、SQLite / MySQL、Uvicorn |
| 前端 | Vue 3、TypeScript、Element Plus、Vite、KaTeX |
| 文档 | python-docx、python-pptx、openpyxl、PyMuPDF、WeasyPrint |
| 可选 OCR | RapidOCR、ONNX Runtime；数学 OCR 另见 requirements-math-ocr.txt |

## 环境要求

- Python 3.12
- Node.js 20（仅前端开发和构建）
- Windows 10/11 或 Linux
- 可选：Docker 24+ 与 Docker Compose

## 本地启动（Windows）

### 后端

```powershell
cd backend
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

编辑 backend 目录下的 .env：

```dotenv
SECRET_KEY=请替换为随机长字符串
INITIAL_ADMIN_USERNAME=admin
INITIAL_ADMIN_PASSWORD=至少16个字符的一次性口令
```

首次启动会把 INITIAL_ADMIN_PASSWORD 写入空库；创建成功后请从 .env 移除它。

```powershell
.\venv\Scripts\python.exe tools\migrate.py upgrade head
.\venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### 前端

```powershell
cd frontend
npm ci
npm run dev
```

打开 http://127.0.0.1:3000。

### 一键启动

项目提供 start.ps1 / stop.ps1（Windows）和 start.sh（Linux）。脚本只管理本项目的两个进程，状态写入 .run/，不会写入仓库。

## Docker

```bash
cp backend/.env.example .env
# 编辑仓库根目录 .env，至少设置 SECRET_KEY 和 INITIAL_ADMIN_PASSWORD
docker compose up -d --build
```

Docker Compose 也会拒绝缺少 SECRET_KEY 的启动。生产部署前请阅读 backend/Dockerfile 中的非 root、只读根文件系统和卷说明。

## 测试

后端：

```bash
cd backend
./venv/Scripts/python.exe -S tools/run_tests.py tests/ -q
```

前端：

```bash
cd frontend
npm run typecheck
npm run build
npm test
```

前端浏览器测试需要 Playwright Chromium；首次运行：

```bash
npx playwright install chromium
```

## 目录

```text
backend/
  app/            FastAPI 路由、模型、服务
  alembic/        数据库迁移
  tests/          后端测试
  tools/          迁移、检查、密码重置等工具
frontend/
  src/            Vue 页面与组件
  tests/          Playwright 浏览器测试
docker-compose.yml
start.ps1 / stop.ps1
```

## 管理员口令

项目不提供默认管理员口令。首次启动通过 INITIAL_ADMIN_PASSWORD 设置。

已有实例可在 backend 目录运行：

```bash
python tools/reset_admin_password.py admin
```

该命令交互式读取新口令，不接受命令行明文。不要把口令写入 README、脚本、日志或 Git 提交。

## 数据与隐私

以下内容不属于源码，默认被 .gitignore 排除：

- backend/.env（SECRET_KEY、AI Key、数据库连接）
- backend/data/（SQLite 数据库）
- backend/uploads/（题目图片）
- backend/backups/、backend/logs/
- .run/、node_modules/、venv/、dist/

公开仓库不要提交真实题库、学生数据、备份包或 API Key。发布演示截图时请使用合成题目。

## OCR、PDF 与许可证

PyMuPDF 采用 AGPL-3.0 或商业双授权；ultralytics（数学 OCR 可选依赖）采用 AGPL-3.0。

因此本项目默认以 **AGPL-3.0** 发布，完整文本见 LICENSE。若需要在闭源或与 AGPL 不兼容的条款下分发，请先替换相关依赖或取得商业授权，并让法务确认。详见 THIRD_PARTY_LICENSES.md。

## 安全

- 不要在公开仓库中提交 .env、数据库、备份、上传文件或真实口令。
- 首次部署后轮换管理员口令，并从 .env 移除 INITIAL_ADMIN_PASSWORD。
- 生产环境请设置 APP_ENV=production、DEBUG=false、固定 SECRET_KEY，并通过反向代理限制访问来源。
- 发现安全问题请阅读 SECURITY.md。

## License

GNU Affero General Public License v3.0（AGPL-3.0）。见 LICENSE。
