# -*- coding: utf-8 -*-
"""storage.db：去重、待推优先有料、冷却轮换。用临时库，不碰真实数据。"""
from __future__ import annotations

from news_ai_job.storage.db import JobStore


def _store(tmp_path) -> JobStore:
    return JobStore(str(tmp_path / "t.db"))


def test_save_dedupes_by_url(tmp_path):
    store = _store(tmp_path)
    try:
        assert store.save("u1", "t1", "c1", {"job_title": "t1"}) is True
        assert store.save("u1", "t1", "c1", {"job_title": "t1"}) is False
        assert store.is_seen("u1") is True
    finally:
        store.close()


def test_pick_pending_prefers_informative_rows(tmp_path):
    """队列里混着兜底条目时，必须先推有职责/要求的那条。"""
    store = _store(tmp_path)
    try:
        store.save("empty", "兜底岗位", "c", {"job_title": "兜底岗位", "responsibilities": [], "requirements": []})
        store.save("full", "完整岗位", "c", {"job_title": "完整岗位", "responsibilities": ["负责训练"]})
        picked = store.pick_pending()
        assert picked["url"] == "full"
    finally:
        store.close()


def test_mark_pushed_and_rotate_cooldown(tmp_path):
    store = _store(tmp_path)
    try:
        store.save("u1", "t1", "c1", {"job_title": "t1", "responsibilities": ["a"]})
        store.mark_pushed("u1")
        assert store.pick_pending() is None
        assert store.pick_rotate(6) is None, "冷却期内不应轮换"
        assert store.pick_rotate(0)["url"] == "u1"
        assert store.stats() == {"pending": 0, "pushed": 1}
    finally:
        store.close()


def test_pick_pending_refuses_empty_rows(tmp_path):
    """
    队列里只剩空壳（无职责无要求）时必须返回 None，
    让 push 去历史轮换，而不是把一张「暂无详细描述」的卡当今日推荐。
    """
    store = _store(tmp_path)
    try:
        store.save("e1", "空壳岗位", "c", {"job_title": "空壳岗位", "responsibilities": [], "requirements": []})
        assert store.pick_pending() is None
    finally:
        store.close()


def test_purge_empty_pending_only_touches_pending(tmp_path):
    """清空壳只能动 pending：历史（pushed）是轮换素材，绝不能删。"""
    store = _store(tmp_path)
    try:
        store.save("keep", "有料待推", "c", {"job_title": "x", "responsibilities": ["a"]})
        store.save("drop", "空壳待推", "c", {"job_title": "y", "responsibilities": []})
        store.save("hist", "历史空壳", "c", {"job_title": "z", "requirements": []})
        store.mark_pushed("hist")

        assert store.purge_empty_pending() == 1
        assert store.is_seen("drop") is False, "删掉才能解除该 url 的封锁，下轮重抓"
        assert store.is_seen("keep") is True
        assert store.is_seen("hist") is True
        assert store.stats() == {"pending": 1, "pushed": 1}
    finally:
        store.close()


def test_seen_same_job_catches_relink(tmp_path):
    """
    同岗换链接：标题带空格/标点抖动、公司名带不带「有限公司」都要能挡住。
    """
    store = _store(tmp_path)
    try:
        store.save(
            "u1",
            "AI 工程师",
            "智源人工智能研究院",
            {"job_title": "AI 工程师", "responsibilities": ["a"]},
        )
        assert store.seen_same_job("AI工程师", "北京智源人工智能研究院有限公司", 3) is True
        assert store.seen_same_job("AI 算法工程师", "智源人工智能研究院", 3) is False
        assert store.seen_same_job("AI 工程师", "另一家公司", 3) is False
        assert store.seen_same_job("AI 工程师", "智源人工智能研究院", 0) is False, "0=关闭规则"
    finally:
        store.close()
