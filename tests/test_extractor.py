# -*- coding: utf-8 -*-
"""generate.extractor：只测纯解析逻辑，不联网、不碰模型。"""
from __future__ import annotations

import json

from news_ai_job.stages.generate.extractor import parse_job_json


def test_parse_plain_json():
    raw = json.dumps(
        {
            "job_title": "AI 算法工程师",
            "company": "某科技",
            "responsibilities": ["负责模型训练"],
            "requirements": ["熟悉 PyTorch"],
            "compensation": "30-50K·15薪",
        },
        ensure_ascii=False,
    )
    info = parse_job_json(raw)
    assert info["job_title"] == "AI 算法工程师"
    assert info["responsibilities"] == ["负责模型训练"]
    assert info["compensation"] == "30-50K·15薪"


def test_parse_strips_markdown_fence():
    raw = '```json\n{"job_title":"x","responsibilities":["a"],"requirements":[]}\n```'
    info = parse_job_json(raw)
    assert info is not None and info["job_title"] == "x"


def test_placeholder_compensation_is_dropped():
    """「面议/未提及」这类占位词必须清空，卡片才不会出现「薪资：面议」。"""
    raw = '{"job_title":"x","responsibilities":["a"],"requirements":["b"],"compensation":"面议"}'
    assert parse_job_json(raw)["compensation"] == ""


def test_empty_sections_kept_as_facts():
    """职责/要求都空但 JSON 合法时，标题与公司仍是页面事实，不该整条丢掉。"""
    info = parse_job_json('{"job_title":"x","company":"c","responsibilities":[],"requirements":[]}')
    assert info is not None
    assert info["job_title"] == "x" and info["company"] == "c"
    assert info["responsibilities"] == []


def test_list_markers_stripped():
    """模型带「- 」或「1. 」时，卡片会渲染成双层符号，必须剥掉。"""
    raw = (
        '{"job_title":"x","responsibilities":["- 负责训练","1. 搭评测"],'
        '"requirements":["• 熟悉 PyTorch","2、能读论文"]}'
    )
    info = parse_job_json(raw)
    assert info["responsibilities"] == ["负责训练", "搭评测"]
    assert info["requirements"] == ["熟悉 PyTorch", "能读论文"]


def test_garbage_returns_none():
    assert parse_job_json("抱歉，我无法完成这个请求。") is None
    assert parse_job_json("") is None


def test_missing_sentinel_becomes_empty():
    """
    提示词要求「绝不能返回空列表」，模型于是改用 ["内容缺失"] 当哨兵。
    这个哨兵不能在卡片上渲染成一条假职责，必须还原成空数组。
    """
    raw = (
        '{"job_title":"x","responsibilities":["内容缺失"],'
        '"requirements":["（内容缺失）"],"compensation":""}'
    )
    info = parse_job_json(raw)
    assert info["responsibilities"] == []
    assert info["requirements"] == []


def test_sentinel_mixed_with_real_items():
    """哨兵混在真内容里时，只丢哨兵、真内容保留。"""
    raw = '{"job_title":"x","responsibilities":["负责训练","内容缺失"],"requirements":[]}'
    assert parse_job_json(raw)["responsibilities"] == ["负责训练"]


def test_prompt_forbids_empty_arrays():
    """提示词必须明确禁止空列表，并要求整段归纳——这是抽取不出内容的直接成因。"""
    from news_ai_job.contracts.models import JobCard
    from news_ai_job.stages.generate.extractor import build_messages

    card = JobCard(
        title="AI 工程师",
        company="某公司",
        salary="",
        card_desc="",
        jd_text="负责模型训练与上线，要求三年以上经验。" * 5,
        url="https://www.zhipin.com/job_detail/x.html",
    )
    user = build_messages(card)[1]["content"]
    assert "绝不能返回空列表" in user
    assert "内容缺失" in user
    assert "归纳" in user
