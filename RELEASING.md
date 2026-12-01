# 发布与依赖维护

## 发布前检查

四项全绿才算可以打 tag：

1. **CI 四个 job 全绿**：Ubuntu 后端、Windows 后端、前端（typecheck / build / 429 项浏览器套件 / 真实导出 UI）、Docker 构建与容器冒烟；
2. **安全页干净**：Dependabot `Open = 0`、Secret scanning 无告警、Push protection 已启用；
3. **干净 clone 能跑通**：新目录 `git clone` → 按 README 启动 → 登录、建题、导出各一次；
4. **PR 流程可用**：从分支开 PR，四个检查挡住合并，`diff-cover` 有明确结论。

## 依赖安全刷新

锁文件由 `uv 0.13.5` 生成，带 SHA256，CI 用 `python tools/lock_dependencies.py --check` 离线校验。

```bash
cd backend
# 1) 只改 requirements/*.in 里的直接依赖版本
# 2) 安全刷新（默认模式只会做最小变动，不会主动升级）
python tools/lock_dependencies.py --uv <uv 0.13.5 的路径> --upgrade
python tools/lock_dependencies.py --check
# 3) 复核：以 pip-audit 结果为准，不要看告警条数（同一公告会按清单数量重复计数）
pip-audit -r requirements.txt --no-deps
pip-audit -r requirements-dev.txt --no-deps
cd ../frontend && npm audit --omit=dev && npm audit
```

刷新后必须：干净安装 + `pip check` + 后端全量 + 前端三条命令。
上游确实没有修复版本的告警，按 [SECURITY.md](SECURITY.md) 的判据 dismiss 并写明理由，不要靠升级掩盖。

## 打 tag 与发布

```bash
git switch main && git pull
git tag -a v1.0.0 -m "v1.0.0"
git push origin v1.0.0
```

然后在 `Releases → Draft a new release` 选择该 tag，正文可直接使用下面的草稿。

### v1.0.0 发布文案（草稿）

````markdown
首个公开版本。

**功能**：五种题型的题库管理、科目树与标签、AI 辅助录入与分析、题库包导入导出、组卷、练习与手动错题本、统计、题目/收藏夹分享、备份与恢复、6 种格式导出（含 PDF 公式渲染）。

**部署**：Windows 一键脚本（`start.ps1`）或 Docker；SQLite 为本机优先方案，MySQL 配置入口保留。首次启动必须显式设置 `INITIAL_ADMIN_PASSWORD`，项目不提供默认口令。

**质量**：后端 4609（Ubuntu）/ 4653（Windows）项测试通过、覆盖率 87.8% / 88.7%；前端 429 项浏览器回归 + 21 项真实导出 UI 回归；Docker 镜像构建与容器冒烟（就绪探针、非 root、只读根盘、卷持久化、schema 篡改 503）通过。

**依赖**：运行时与开发锁均带 SHA256，CI 离线校验；Dependabot 中已评估的告警及理由见 `SECURITY.md`。

**许可**：AGPL-3.0。PyMuPDF 与可选的 ultralytics 采用 AGPL-3.0/商业双授权，闭源分发前请替换依赖或取得商业授权，详见 `THIRD_PARTY_LICENSES.md`。
````

## 已知长期项

- **Windows 后端耗时**在 40～75 分钟间波动（上限 90 分钟）。逼近上限时二选一：提到 120 分钟，或把 Windows 收敛成只跑 Windows 专属契约。
- **覆盖率余量**：Ubuntu 约 87.8%，门禁 85%，新增未覆盖分支时要留意。
- **可选 OCR 扩展**（`requirements/math-ocr.in`）不进镜像、不由 CI 安装；升级其中的 `transformers` 需要人工在本机跑一次识图验证。
- **Dependabot 会重新出现告警**：`vite`（开发期）与 `transformers`（可选 OCR）随上游发版会再冒出来，按 `SECURITY.md` 重新评估，不当成回归。
