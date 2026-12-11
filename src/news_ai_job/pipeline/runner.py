# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] pipeline/runner.py
[职责] 一轮的编排：crawl -> generate -> store -> push。
       阶段间互相隔离：采集挂了照样把队列里的推出去；单条抽取失败只走兜底。
=====================================================================
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from news_ai_job.core.logger import get_logger
from news_ai_job.stages.crawl.boss import crawl_jobs
from news_ai_job.stages.generate.client import LLMClient
from news_ai_job.stages.generate.extractor import extract_job
from news_ai_job.stages.push.card_builder import build_fallback_text, build_job_card
from news_ai_job.stages.push.feishu_sender import FeishuSender, RateLimiter
from news_ai_job.storage.db import JobStore

logger = get_logger(__name__)


def build_client(cfg: dict) -> LLMClient | None:
    """按配置造 LLM 客户端；任何一处缺失就返回 None，下游走兜底。"""
    llm = cfg.get("llm") or {}
    try:
        return LLMClient(
            base_url=str(llm.get("base_url") or ""),
            api_key=str(llm.get("api_key") or ""),
            model=str(llm.get("model") or ""),
            timeout=float(llm.get("timeout") or 90),
            max_retries=int(llm.get("retries") or 1),
            max_tokens=int(llm.get("max_tokens") or 4000),
            disable_thinking=bool(llm.get("disable_thinking", True)),
        )
    except Exception as exc:
        logger.error("LLM 客户端初始化失败（将走兜底）: %s", exc)
        return None


def collect(cfg: dict, store: JobStore, client: LLMClient | None) -> int:
    """
    # [表面] 抓一轮岗位，对没见过的做三段式抽取并入库
    # [本质] 三件事按顺序做：
    #        1) 先清掉队列里「无职责无要求」的空壳条目，解除它们对 url 的封锁，
    #           这样下面对同一岗位才能重新抓详情、重新抽取；
    #        2) 把 store.is_seen 交给爬虫，让详情页配额只花在未入库的岗位上
    #           （此前固定给列表前 3 条，而那 3 条永远是最早入库的老岗）；
    #        3) 抽取前拦一道薄 JD：正文都没拿到就别烧 token，也别入库
    # [后果] 返回新入库条数；抽取失败的岗位不会被存成空壳
    """
    src = cfg.get("job_source") or {}
    extract_limit = int(src.get("extract_limit") or 3)
    min_jd_chars = int(src.get("min_jd_chars") or 60)
    dedupe_days = float((cfg.get("dedupe") or {}).get("title_company_days") or 0)

    purged = store.purge_empty_pending()
    if purged:
        logger.info("[Job] 清掉 %d 条空壳待推（无职责无要求），下轮会重抓详情重抽", purged)

    cards = crawl_jobs(cfg, seen=store.is_seen)
    if not cards:
        logger.warning("[Job] 本轮没抓到岗位，改用库里已有条目")
        return 0

    # [表面] 两层去重：url 完全相同，以及「同标题 + 同公司」在近期出现过
    # [本质] Boss 换个招聘人、重新发布一次就会给新的 job_detail id，
    #        url 主键挡不住，群里就会几天内收到同一个岗位
    # [后果] 同岗不同链不再重复入库；被跳过的卡不入库，下轮还会再判一次（很便宜）
    fresh: list = []
    dup_titles = 0
    for card in cards:
        if store.is_seen(card.url):
            continue
        if store.seen_same_job(card.title, card.company, dedupe_days):
            dup_titles += 1
            logger.info("[Job] 近期已有同岗（同标题同公司），跳过: %s", card.title[:30])
            continue
        fresh.append(card)
    new_count = len(fresh)
    fresh = fresh[:extract_limit]
    logger.info(
        "[Job] 列表 %d 条，未入库 %d 条（其中同岗重复 %d 条已过滤），本轮抽取 %d 条",
        len(cards),
        new_count,
        dup_titles,
        len(fresh),
    )

    saved = 0
    for card in fresh:
        # [表面] 正文太短就不抽、不入库
        # [本质] 详情页没取到 JD 时，card.jd 会退回列表页的标签（「C/C++ 机器学习」），
        #        拿它去问模型只能得到空数组；存下来就变成一条永久空壳。
        #        不入库 = 该 url 保持「未见」状态，下一轮还会再试一次详情页
        # [后果] 队列里不再新增空壳；代价是这类岗位每轮多试一次详情页
        if len(card.jd.strip()) < min_jd_chars:
            logger.warning(
                "[Job] 跳过 JD 过薄的岗位（%d 字 < %d，详情页没取到正文）: %s",
                len(card.jd.strip()),
                min_jd_chars,
                card.title[:30],
            )
            continue

        info = extract_job(card, client)
        title = str(info.get("job_title") or card.title)
        company = str(info.get("company") or card.company)
        if store.save(card.url, title, company, info):
            saved += 1
            logger.info(
                "[Job] 入库: %s | 职责 %d 条 / 要求 %d 条 / 待遇 %s",
                title[:30],
                len(info.get("responsibilities") or []),
                len(info.get("requirements") or []),
                "有" if info.get("compensation") else "无",
            )
    return saved


def push(cfg: dict, store: JobStore, dry_run: bool = False) -> dict:
    """
    # [表面] 挑一条推给飞书
    # [本质] 优先推 pending（新抓的、且职责/要求齐全的），
    #        没有就从历史里轮换一条最久没推的——岗位池几天才换一批
    # [后果] 返回 {ok, url, title, message}
    """
    push_cfg = cfg.get("push") or {}
    cooldown = float(push_cfg.get("cooldown_hours") or 6)

    record = store.pick_pending()
    from_rotate = False
    if record is None:
        record = store.pick_rotate(cooldown)
        from_rotate = record is not None
    if record is None:
        logger.error("[Job] 没有可推的岗位（队列空且冷却期内无历史可轮换）")
        return {"ok": False, "reason": "no_record"}

    card = build_job_card(record)
    title = str((record.get("info") or {}).get("job_title") or record.get("title") or "")

    if dry_run:
        out_dir = Path(cfg["logging"]["dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"card_dryrun_job_{datetime.now():%Y%m%d_%H%M%S}.json"
        out_file.write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(card, ensure_ascii=False, indent=2))
        logger.info("[Job] dry-run：卡片已写入 %s（未发送）", out_file)
        return {"ok": True, "dry_run": True, "url": record["url"], "title": title}

    sender = FeishuSender(
        cfg["webhook_url"],
        cfg.get("webhook_secret") or "",
        RateLimiter(1.0),
        chat_name=cfg.get("chat_name") or "",
    )
    result = sender.send_card(card)
    if result.get("code") != 0:
        # [表面] 卡片被拒时退回纯文本，尽力把信息送到
        # [本质] 卡片校验规则会变，一次模板调整就可能整卡被拒
        # [后果] 推送成功率显著提高，只是排版降级
        logger.warning("[Job] 卡片发送失败，退回纯文本重试")
        result = sender.send_text(build_fallback_text(record))

    if result.get("code") == 0:
        store.mark_pushed(record["url"])
        logger.info(
            "[Job] 推送成功%s: %s | message_id=%s",
            "（历史轮换）" if from_rotate else "",
            title[:40],
            result.get("message_id"),
        )
        return {"ok": True, "url": record["url"], "title": title, "message_id": result.get("message_id")}

    logger.error("[Job] 推送失败 code=%s msg=%s", result.get("code"), result.get("msg"))
    return {"ok": False, "reason": result.get("msg"), "url": record["url"], "title": title}
