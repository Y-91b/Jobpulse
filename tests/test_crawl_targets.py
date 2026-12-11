# -*- coding: utf-8 -*-
"""
stages/crawl/boss：详情页配额分配。

这是「卡片上没职责/要求」的根因回归测试：
列表页前排永远是同一批热门岗，它们早已入库；如果按位置切前 N 条，
配额会被老岗整轮占住，真正要入库的新岗拿不到 JD，抽取时只看到
列表页上几个技能标签，模型只能返回空数组。纯函数，不启动浏览器。
"""
from __future__ import annotations

from news_ai_job.contracts.models import JobCard
from news_ai_job.stages.crawl.boss import _detail_targets


def _card(url: str, title: str = "岗位") -> JobCard:
    return JobCard(
        title=title, company="某公司", salary="", card_desc="",
        jd_text="", url=url,
    )


def test_quota_skips_already_stored_cards():
    """前 3 条都已入库时，配额必须让给后面的新岗，而不是空跑老岗。"""
    cards = [_card(f"https://www.zhipin.com/job_detail/old{i}.html") for i in range(3)]
    cards += [_card(f"https://www.zhipin.com/job_detail/new{i}.html") for i in range(2)]
    stored = {c.url for c in cards[:3]}

    targets = _detail_targets(cards, seen=lambda u: u in stored, limit=3)

    assert [c.url.rsplit("/", 1)[-1] for c in targets] == ["new0.html", "new1.html"]


def test_quota_respects_limit_for_fresh_cards():
    cards = [_card(f"https://www.zhipin.com/job_detail/n{i}.html") for i in range(8)]
    assert len(_detail_targets(cards, seen=lambda u: False, limit=3)) == 3


def test_no_detail_fetch_when_everything_stored():
    """全已入库时一条详情页都不进——省掉 3 次白跑的页面加载。"""
    cards = [_card(f"https://www.zhipin.com/job_detail/x{i}.html") for i in range(5)]
    assert _detail_targets(cards, seen=lambda u: True, limit=3) == []


def test_without_seen_keeps_positional_behavior():
    """不传 seen（老调用方式）时退回按位置切，接口保持兼容。"""
    cards = [_card(f"https://www.zhipin.com/job_detail/x{i}.html") for i in range(5)]
    assert len(_detail_targets(cards, None, 2)) == 2
