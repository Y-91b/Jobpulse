# 架构说明 · news_ai_job（AI 岗位日报）

## 1. 分层

```
src/news_ai_job/
├── main.py                 CLI：解析参数 -> 加载配置 -> 起一轮
├── core/                   核心，无业务逻辑，被所有层依赖
│   ├── paths.py            唯一的路径真相（项目根/配置/数据/日志）
│   ├── config.py           读 yaml + .env，env 覆盖，校验，路径转绝对
│   ├── logger.py           控制台 + 按天轮转，幂等
│   ├── text.py             空白折叠/截断/去标签/中英判断
│   └── errors.py           ConfigError / CrawlError / LLMError
├── contracts/models.py     数据契约：JobCard（抓取产出，下游只认它）
├── stages/
│   ├── crawl/boss.py       Camoufox 抓 Boss 直聘（列表卡 + 详情页 JD + 福利标签）
│   ├── generate/
│   │   ├── client.py       OpenAI 兼容客户端（超时/重试/熔断/关思考模式）
│   │   └── extractor.py    三段式抽取：职责 / 要求 / 待遇
│   └── push/
│       ├── card_builder.py 飞书 2.0 interactive 卡片（纯函数）
│       └── feishu_sender.py 群机器人 webhook + 令牌桶限流
├── pipeline/runner.py      编排：collect -> push
└── storage/db.py           SQLite：去重、pending/pushed 状态机、轮换
```

依赖方向严格单向：`main → pipeline → stages → contracts/core`，`core` 不反向依赖任何业务包。

## 2. 一轮的数据流

```
Boss 列表页 ──JobCard──> 去重（url + 同岗）──> LLM 三段式 ──> SQLite(pending)
   │ 详情页配额只给未入库的卡                                       │
   └──────────────────────────────                pick_pending（只取有职责/要求的）
                                                                    ▼
                                                  飞书卡片 ──失败──> 纯文本兜底
                                                                    │
                                                              mark_pushed
```

**详情页配额按「是否已入库」发放**，不按列表位置。列表页前排永远是同一批热门岗，
它们早就入库了；按位置切前 3 条会让配额整轮被老岗占住，真正要入库的新岗拿不到 JD，
抽取时只看到列表页上几个技能标签（如 `C/C++ 机器学习`），模型只能返回空数组 ——
这就是卡片上出现过「未能抽出职责与要求」的根因。

## 3. 错误策略（三层，语义互不混淆）

| 异常 | 触发点 | 上层动作 |
|---|---|---|
| `ConfigError` | 启动加载配置 | 打印 FATAL，exit 2，不启动 |
| `CrawlError` | 风控/无卡/浏览器起不来 | 打 ERROR 堆栈；**仍然用库里存量推送**，本轮不再采集 |
| `LLMError` | 模型连续失败/空回复 | 该条走结构化兜底（标题+公司+福利），不影响整轮 |

## 4. 关键设计取舍

- **抓取绝不降级**：`stages/crawl/boss.py` 里没有 `requests`、没有 RSS、没有 `except: return []`。
  风控页与"今天真没岗位"必须能从日志和退出码上区分，所以前者抛 `CrawlError`。
- **空槽位整段跳过**：卡片层对每个槽位独立判空，`compensation` 为空时连「薪资：」四个字都不渲染。
- **dry-run 不改状态**：只写 `logs/card_dryrun_job_*.json` 并打印，不动 `pending/pushed`。
- **Boss 必须 `headless=False`**：无头必被风控；定时任务会弹一个 Firefox 窗口，属预期。
- **未登录拿不到薪资，但福利标签完整**：`compensation` 优先用薪资，没有就用 `.job-tags` 拼「福利：…」，全部来自页面事实。
- **正文没拿到就不入库**：`job_source.min_jd_chars`（默认 60）是底线。详情页没取到正文时
  `JobCard.jd` 会退回列表页标签，拿它问模型只能得到空数组；存下来就是一条永久空壳。
  不入库 = 该 url 保持「未见」，下一轮还会再试一次详情页。
- **排队里没有「有料」条目就宁可不推**：`pick_pending` 拒绝返回空壳，改走历史轮换。
  否则会推出一张只有标题、写着「暂无详细描述」的卡。
- **空壳会被清掉重抓**：`purge_empty_pending()` 每轮开头删掉「无职责无要求」的 pending 条目，
  解除它对 url 的封锁（url 在表里就永远不会再被抓），下一轮重新抓详情、重新抽。
- **去重是两层**：url 主键挡同一链接；`dedupe.title_company_days`（默认 3 天）挡
  「换个 job_detail id 重新发布的同一个岗位」，比较时忽略空格/标点/公司名后缀抖动。
- **不靠固定 sleep 等详情页**：详情页会先跳 `security.html`「请稍候」再回跳，正文是异步挂载的，
  所以显式 `wait_for_selector('.job-sec-text', timeout=10000)`，而不是睡 1.2 秒赌运气。

## 5. 配置来源（优先级从高到低）

1. 环境变量（`LLM_API_KEY` / `FEISHU_WEBHOOK_URL` / …）
2. 项目根 `.env`
3. `config/config.yaml`

`config/settings.py` 是**只读快照**（路径常量 + 环境变量清单），供运维脚本/测试使用，业务代码不从这里取可变配置。

## 6. 已知限制

- Boss 未登录：薪资数字被抹掉，只剩福利标签。
- 详情页最多 3 条/轮（`job_source.detail_limit`，**只算未入库的岗位**），控总耗时。
- 同一岗位再次轮换推送的冷却 6 小时（`push.cooldown_hours`）。
- 岗位池几天才换一批，因此 pending 空时会从历史轮换，避免断更。
- 排查「为什么没抽出职责/要求」：把 `job_source.debug_dump` 置 true，本轮抓到的
  原文会落到项目根 `debug_job.txt`（每条带 jd 字数与正文前 800 字），
  日志里另有 `[Boss] 详情 JD N 字` 一行可直接看出详情页是否取到正文。
