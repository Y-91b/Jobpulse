# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] core/text.py
[职责] 纯文本函数：空白折叠、截断、去标签、中英判断。无副作用、无依赖。
=====================================================================
"""
from __future__ import annotations

import re

_WHITESPACE_RE = re.compile(r"\s+")
_TAG_RE = re.compile(r"<[^>]+>")


def collapse_spaces(text: str) -> str:
    """连续空白压成一个空格。卡片 markdown 里换行缩进毫无意义还撑版面。"""
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", text).strip()


def truncate(text: str, limit: int, suffix: str = "…") -> str:
    """按字符截断并加省略号。中文 len() 就是字符数，够用。"""
    if text is None:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + suffix


def strip_html(text: str) -> str:
    """去标签 + 折叠空白。"""
    if not text:
        return ""
    return collapse_spaces(_TAG_RE.sub(" ", text))


def looks_english(text: str) -> bool:
    """
    # [表面] 判断文本是否以英文为主
    # [本质] 统计前 300 字符里 CJK 占比，超过一成即视为中文为主
    # [后果] 决定要不要让模型翻译标题
    """
    sample = (text or "")[:300]
    if not sample:
        return False
    cjk = 0
    total = 0
    for ch in sample:
        if ch.isalpha():
            total += 1
            code = ord(ch)
            if 0x4E00 <= code <= 0x9FFF or 0x3000 <= code <= 0x303F:
                cjk += 1
    if total == 0:
        return False
    return cjk / total < 0.10
