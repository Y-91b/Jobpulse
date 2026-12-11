# -*- coding: utf-8 -*-
"""push.card_builder：卡片 JSON 的硬性约束（空槽位不渲染、方括号转全角）。"""
from __future__ import annotations

import json

from news_ai_job.stages.push.card_builder import build_job_card


def _record(**info) -> dict:
    return {
        "url": "https://www.zhipin.com/job_detail/x.html",
        "title": "AI 工程师",
        "company": "某公司",
        "info": info,
    }


def _dump(card: dict) -> str:
    return json.dumps(card, ensure_ascii=False)


def test_full_card_has_three_sections():
    card = build_job_card(
        _record(
            job_title="AI 算法工程师",
            company="某科技",
            responsibilities=["负责模型训练", "搭评测体系"],
            requirements=["3 年 NLP 经验"],
            compensation="30-50K·15薪",
        )
    )
    text = _dump(card)
    assert "岗位职责" in text and "任职要求" in text and "薪资与福利" in text
    assert card["header"]["template"] == "blue"


def test_empty_slots_are_skipped():
    card = build_job_card(_record(job_title="AI 工程师", company="某公司", responsibilities=["a"]))
    text = _dump(card)
    assert "薪资：" not in text  # 空薪资不留残壳
    assert "任职要求" not in text


def test_square_brackets_become_fullwidth():
    """标题里的 [ ] 会打断 markdown 链接语法。"""
    card = build_job_card(_record(job_title="AI 工程师 [急招]", responsibilities=["a"]))
    assert "【急招】" in _dump(card)


def test_bare_benefits_get_prefix():
    """只有福利清单时补「福利：」，避免一行没主语的名词。"""
    card = build_job_card(
        _record(job_title="x", responsibilities=["a"], compensation="五险一金、年终奖")
    )
    assert "福利：五险一金" in _dump(card)


def test_empty_jd_uses_gentle_placeholder():
    """
    职责/要求都缺时不能写「未能抽出」（像是在报故障），
    换成中性的「暂无详细描述，请查看原文」。
    """
    card = build_job_card(_record(job_title="招聘实习生", company="某研究院"))
    text = _dump(card)
    assert "暂无详细描述，请查看原文" in text
    assert "未能抽出" not in text


def test_placeholder_absent_when_sections_exist():
    card = build_job_card(_record(job_title="x", responsibilities=["负责训练"]))
    assert "暂无详细描述" not in _dump(card)
