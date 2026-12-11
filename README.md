# news_ai_job · AI 岗位日报机器人

Boss 直聘抓 AI 岗位 -> LLM 抽成「职责 / 要求 / 薪资与福利」三段 -> 飞书 2.0 卡片推群。

## 快速开始

```bash
cd D:/!pythonproject/feishu_bot/news_ai_job

# 1. 环境（已就绪，无需重装）
#    .venv 里已有 camoufox 0.5.8 / playwright / openai / pyyaml / dotenv
#    ⚠️ 严禁 pip install camoufox、严禁 python -m camoufox fetch

# 2. 配置（二选一）
cp .env.example .env          # 填 LLM_API_KEY / FEISHU_WEBHOOK_URL
# 或者直接改 config/config.yaml（本地开发最省事）

# 3. 跑一轮
./.venv/Scripts/python.exe main.py --once
```

## 常用命令

| 命令 | 作用 |
|---|---|
| `python main.py --once` | 抓取 + 抽取 + 推送（定时任务跑的就是这个） |
| `python main.py --once --dry-run` | 只生成卡片 JSON 到 `logs/`，不发群 |
| `python main.py --once --no-push` | 只抓取入库 |
| `python main.py --push-only` | 不抓取，只推队列里的待推条目 |
| `python main.py --stats` | 看队列：`{"pending": n, "pushed": m}` |
| `make test` / `make lint` | pytest（23 例）/ ruff |

## 目录

```
config/       config.yaml（运行参数+密钥）  settings.py（只读常量）
src/news_ai_job/
  core/       路径、配置、日志、文本、异常
  contracts/  JobCard
  stages/     crawl(boss) / generate(client, extractor) / push(card_builder, feishu_sender)
  pipeline/   runner
  storage/    SQLite
tests/        离线单测，不联网
docs/         architecture.md
logs/         运行日志 + dry-run 卡片
```

## Docker 部署（CentOS 7 / 内网）

目标服务器 glibc 只有 2.17，Camoufox 要求 ≥ 2.28，所以走镜像而非宿主机直装。
镜像基于 `python:3.10-slim-bullseye`（Python 3.10.18 + glibc 2.31，实测）。

本项目与 TechRadar 的关键差异：`headless: false`（Boss 反爬），
所以镜像内起了 **Xvfb 虚拟屏**（`DISPLAY=:99`），配置一行都不用改。

```bash
# 1. 构建（首次会装系统库 + 拉浏览器内核，10~30 分钟属正常）
docker compose up -d --build

# 2. 看日志
docker compose logs -f

# 3. 只跑一轮 / 查队列
docker compose run --rm news-ai-job python main.py --once --dry-run
docker compose run --rm news-ai-job python main.py --stats
```

前置条件只有两个：

- **`.env` 必须在项目根目录**（被 `.gitignore` 排除，clone 下来没有，需单独传）
- **浏览器内核**：无 `.docker-assets/camoufox-*-lin*.zip` 时构建期联网 fetch；
  服务器出不了 GitHub 必须放离线包（约 1.3 GB，不进仓库）

完整步骤与排错见 [`docs/deployment.md`](docs/deployment.md)。

## 注意

- **会弹 Firefox 窗口**：Boss 反爬要求 `headless: false`，属正常现象，别关它。
- **不要重复装 Camoufox 内核**：内核在 `%LOCALAPPDATA%\camoufox\...\156.0.1-beta.36`，与 venv 无关。
- **定时任务**：每日 08:00 / 20:00，命令是 `python main.py --once`。
- 模型若返回空串，检查 `config.yaml` 的 `llm.disable_thinking`（该模型会先吃 reasoning 预算）。
