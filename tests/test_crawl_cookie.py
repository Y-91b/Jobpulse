# -*- coding: utf-8 -*-
"""
stages/crawl/boss：登录态 Cookie 的解析与注入。

这是「被风控/登录墙拦截」的回归测试。Boss 未登录时薪资被抹成「元」、
详情页频繁跳 security.html，带上真实登录 Cookie 后才会按已登录用户下发。
纯函数，不启动浏览器。
"""
from __future__ import annotations

from news_ai_job.stages.crawl.boss import _parse_cookie


def test_parse_basic_pairs():
    raw = "wt2=abc; wbg=def; zp_at=ghi"
    got = _parse_cookie(raw)
    assert [c["name"] for c in got] == ["wt2", "wbg", "zp_at"]
    assert [c["value"] for c in got] == ["abc", "def", "ghi"]


def test_value_containing_equals_is_not_truncated():
    """__zp_stoken__ 的值里常带 '='，按第一个 '=' 切才不会截断。"""
    raw = "__zp_stoken__=T2gBcD09Xm9k; wt2=xyz=="
    got = {c["name"]: c["value"] for c in _parse_cookie(raw)}
    assert got["__zp_stoken__"] == "T2gBcD09Xm9k"
    assert got["wt2"] == "xyz=="


def test_tolerates_headers_noise():
    """整段粘贴时可能带换行、多余分号、引号，都不能变成脏 cookie。"""
    raw = '  wt2=abc ;;\n wbg="def" ;  ; =bad '
    got = {c["name"]: c["value"] for c in _parse_cookie(raw)}
    assert got == {"wt2": "abc", "wbg": "def"}


def test_empty_cookie_returns_empty_list():
    assert _parse_cookie("") == []
    assert _parse_cookie("   ") == []


def test_cookie_carries_url_for_add_cookies():
    """add_cookies 必须能确定作用域，否则 Playwright 直接抛错。"""
    assert all(c["url"] == "https://www.zhipin.com" for c in _parse_cookie("a=1"))
