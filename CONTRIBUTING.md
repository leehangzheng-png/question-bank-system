# 贡献指南

## 提交前必须通过

后端（`-S` 不能省略，完整套件保留 85% 覆盖率门禁）：

```bash
cd backend
./venv/Scripts/python.exe -S tools/run_tests.py tests/ -q      # Windows
python -S tools/run_tests.py tests/ -q                          # Linux/macOS
```

前端：

```bash
cd frontend
npm run typecheck && npm run build && npm test
```

只跑受影响的文件时可以追加 `--no-cov`，但提交前至少要跑一次完整套件。

## 依赖改动

- **只改 `backend/requirements/*.in`**，不要手改 `requirements*.txt` —— 那些是 `uv` 生成的哈希锁，手改会让 CI 的 `lock_dependencies.py --check` 失败。
- 重新生成锁：`python tools/lock_dependencies.py --uv <uv 0.13.5 的路径>`，然后 `--check` 自检。
- 安全刷新（把每个包抬到允许范围内最新）：加上 `--upgrade`，详见 [RELEASING.md](RELEASING.md)。

## 代码约定

- 答案格式统一走 `app/services/answer_format.py`，不要在别处自行解析。
- 新 API 路由必须在 `app/main.py` 的 `ROUTE_REGISTRY` 注册；router 一律使用 `APIRouter(route_class=CommitRoute)`，否则提交会退回到响应之后（`tests/test_route_commit_contract.py` 会拦）。
- 删除题目走 `image_lifecycle.retire_questions`，不要在事务提交前直接删文件。
- 阻塞 IO（subprocess、大文件）在 async 上下文里用 `asyncio.to_thread` 包裹。

## 测试约定

- 不要为了让 CI 变绿而放宽断言、跳过用例或降低覆盖率门禁。
- 平台相关的跳过条件用**能力判断**（例如 `engine_available()`），不要用平台名推断。
- 浏览器用例等待「状态真的生效」而不是固定时间；文件内首次导航先热身，避免 CI 冷启动编译超时。

## Pull Request

- 说明改了什么、影响面、跑了哪些命令；
- 涉及界面的改动附截图（**必须用合成题目，不要出现真实题库或学生信息**）。
