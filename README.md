# 题库管理系统

[![CI](https://github.com/leehangzheng-png/question-bank-system/actions/workflows/ci.yml/badge.svg)](https://github.com/leehangzheng-png/question-bank-system/actions/workflows/ci.yml)

一个自托管的题库管理与答题练习系统：题目 CRUD、科目树、标签、AI 辅助录入、题库包导入导出、组卷、练习与错题本、统计、分享和备份恢复。

> 当前定位是 **Windows / SQLite 本机优先**，也提供 Docker 与 MySQL 配置入口。首次启动必须显式设置管理员口令，项目不提供默认口令。

## 快速开始（约 60 秒）

装好 **Python 3.12** 与 **Node.js 20**（都在 PATH 里），然后：

```powershell
git clone https://github.com/leehangzheng-png/question-bank-system.git
cd question-bank-system
.\start.ps1          # 也可以直接双击 start.bat
```

首次运行脚本会：建 `backend/venv` 并安装后端依赖 → `npm ci` 安装前端依赖 → **自动生成 `backend/.env`** 并请你设置管理员口令 → 启动前后端 → 打开 <http://127.0.0.1:3000>。

| 项 | 值 |
|---|---|
| 访问地址 | <http://127.0.0.1:3000>（后端 API 在 <http://127.0.0.1:8000>，接口文档 `/docs`） |
| 用户名 | `admin`（可在 `backend/.env` 的 `INITIAL_ADMIN_USERNAME` 修改） |
| 口令 | 首次启动时你设置的那个（≥16 个 ASCII 字符；不回显、不写日志） |
| 停止 | `.\stop.ps1` —— 只停止本项目记录的两个进程 |

> 登录成功后请把 `backend/.env` 里的 `INITIAL_ADMIN_PASSWORD` 这一行删掉；改口令可运行 `backend/tools/reset_admin_password.py`。

不想用脚本：见[本地启动（Windows）](#本地启动windows)手动两步，或[用 Docker](#docker)一条命令。

## 功能

- 题库：五种题型、题目图片、公式、答案状态、批量编辑与删除
- 分类：科目树、章节、标签治理
- 导入导出：CSV / Excel / JSON / Word / PDF、题库包、试卷导出（版式对齐真题：选项并排、页脚页码、图下图注、图片三档尺寸，组卷预览与导出逐页一致）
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

- Python 3.12（必须）
- Node.js 20（本机启动需要：一键脚本会 `npm ci` 并跑 Vite；只用 Docker 时不需要）
- Windows 10/11 或 Linux
- 可选：Docker 24+ 与 Docker Compose
- 首次启动必须设置管理员口令（≥16 个 ASCII 字符），项目不提供默认口令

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

```powershell
.\start.ps1                        # 启动，结束时按回车关闭窗口
.\start.ps1 -NoBrowser             # 不自动开浏览器
.\start.ps1 -AdminPassword "……"     # 首次启动直接给口令（脚本/CI 用，不交互）
.\stop.ps1                         # 只停止本项目记录的两个进程
start.bat                          # 等价于双击（带中文提示）
```

脚本做的事（`startup-launch.ps1`）：没有 `backend/venv` 就 `python -m venv` + `pip install -r requirements.txt`；没有 `frontend/node_modules` 就 `npm ci`；**首次运行自动从 `backend/.env.example` 生成 `backend/.env`**（随机 `SECRET_KEY` + 你设置的管理员口令，文件保持纯 ASCII）；启动 `uvicorn:8000` 与 `vite:3000`，轮询 `/api/health` 直到 `ready` 才报告成功；进程状态写入 `.run/services.json`，`.run/` 与 `backend/.env` 都不进仓库。

> 两个 `.env` 位置别混：**本机脚本用 `backend/.env`**；**Docker 用仓库根目录的 `.env`**（compose 读取）。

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

## 更新日志

### v1.2.0（2026-12-15）

- **试卷排版精修**：题号顶格、续行悬挂缩进两个字；图注紧跟图、居中于图片宽度；数字与关系式（`0≤t≤36`、`x=±4`）不再被拆行；带图选项作为独立块缩进；多图题不再错挂「第 N 题图」。
- **公式健壮性**：超预算公式按顶层 `+/-` 拆段渲染，仍不行就退回可读纯文本（预览与宽松模式）；**正式导出 API 保持严格**——坏公式返回 422/413、不产生附件。行内小图只用于窄小分式（宽 ≤ 3×字号），示意图恢复按 DPI 物理尺寸导出。
- **答案数据**：写入时自动修复 JSON 双重编码的答案；新增只做正确方向的修复工具 `repair_answer_json_column.py`（dry-run + 备份）与全库公式体检 `audit_math_rendering.py`。
- **其他**：`reset_admin_password.py` 支持直接运行与 `--show`；导出期删除零宽字符；组卷预览只在预览页签可见时刷新。

### v1.1.0（2026-12-03）

- **试卷版式对齐真实试卷**：选项按实测宽度并排（一行 4 个 / 长选项 2 个 / 含图独占一行）；选择题与判断题不留答题空间、只留「（　　）」；题号与题干同行；页脚「第 X 页 共 Y 页」；题干以图结尾时在图下加「第 N 题图」图注。同一份 7 题试卷由 4 页压到 **2 页**。
- **图片尺寸三档**：小 / 中 / 大 = 版心高的 7% / 13% / 18%（中档约 34mm），在组卷页与导出对话框里都能选，预览与导出同步；小于上限的图保持原始大小。
- **组卷预览 = 导出**：预览改为用同一个导出器排版后逐页栅格化，屏幕上的分页就是导出的分页；顺带修掉删/加题后出现空页、以及隐藏测量容器图片上限不一致导致的页尾大片留白。
- **导出健壮性**：主字体缺字时自动回退到系统中文字体（不再出现方框）；导出期把 `U+2022 •` 归一化为 `·`，库内原文不动。

## 文档

| 文档 | 内容 |
|---|---|
| [使用手册.md](使用手册.md) | 面向使用者的完整操作说明（题库、导入、组卷、练习、分享、备份） |
| [使用说明.md](使用说明.md) | 更短的上手说明 |
| [RELEASING.md](RELEASING.md) | 发布流程、依赖刷新与已知长期项 |
| [SECURITY.md](SECURITY.md) | 安全策略、已评估的依赖告警与 CodeQL 判据 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 贡献方式与 PR 检查项 |
| [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) | 第三方许可证与 AGPL 注意事项 |

## License

GNU Affero General Public License v3.0（AGPL-3.0）。见 LICENSE。