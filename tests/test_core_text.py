# -*- coding: utf-8 -*-
"""core.text 纯函数：不做 IO，直接断言。"""
from __future__ import annotations

from news_ai_job.core.text import collapse_spaces, looks_english, strip_html, truncate


def test_collapse_spaces():
    assert collapse_spaces("  a \n\n b\t c  ") == "a b c"
    assert collapse_spaces("") == ""


def test_truncate_keeps_short_text():
    assert truncate("短文本", 10) == "短文本"
    assert truncate("x" * 20, 5) == "xxxxx…"
    assert truncate(None, 5) == ""


def test_strip_html():
    assert strip_html("<p>你好  世界</p>") == "你好 世界"


def test_looks_english():
    assert looks_english("OpenAI releases a new model today") is True
    assert looks_english("这是一条完全中文的标题，讲模型发布") is False
    assert looks_english("") is False
