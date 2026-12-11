# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] news_ai_job/storage.py
[职责] 岗位条目的 SQLite 持久化：去重、待推队列、轮换历史。
      标准库 sqlite3，不引 ORM——本项目只有一张表。
=====================================================================
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from news_ai_job.core.logger import get_logger

logger = get_logger(__name__)

# [表面] 只留中英文数字
# [本质] 同一岗位换个链接时，标题常带全角空格/标点差异（「AI 工程师」vs「AI工程师」），
#        公司名有时带不带「有限公司」后缀，逐字比会漏判
# [后果] 归一化后再比，「同岗不同链」能挡住
_NORM_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")

# [表面] 公司名常见后缀
# [本质] DB 里存的是模型给的简称，列表页给的是工商全称，
#        不剥后缀就会把「北京智源人工智能研究院」和「智源人工智能研究院」判成两家
# [后果] 公司维度也能对上
_COMPANY_SUFFIXES = ("股份有限公司", "有限责任公司", "有限公司", "集团", "公司")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    url         TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    company     TEXT,
    payload     TEXT NOT NULL,          -- 三段式结构化 JSON
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending / pushed
    created_at  TEXT NOT NULL,
    pushed_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
"""


def _norm(text: str) -> str:
    """归一化：小写 + 只留中英文数字。"""
    return _NORM_RE.sub("", (text or "").lower())


def _norm_company(text: str) -> str:
    """归一化公司名：在 _norm 基础上去掉常见后缀。"""
    value = _norm(text)
    for suffix in _COMPANY_SUFFIXES:
        if value.endswith(suffix) and len(value) > len(suffix) + 1:
            value = value[: -len(suffix)]
            break
    return value


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class JobStore:
    """
    # [表面] 一张 jobs 表 + 几个方法
    # [本质] url 做主键天然去重；status 做 pending/pushed 状态机，
    #        推送失败保持 pending，下一轮自动补发
    # [后果] 不会重复推送同一条岗位，也不会漏掉没推成功的
    """

    def __init__(self, db_path: str) -> None:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def is_seen(self, url: str) -> bool:
        """是否抓过（不论推没推）。"""
        cur = self._conn.execute("SELECT 1 FROM jobs WHERE url = ? LIMIT 1", (url,))
        return cur.fetchone() is not None

    def seen_same_job(self, title: str, company: str, days: float = 3) -> bool:
        """
        # [表面] 最近 N 天内是否存过「同标题 + 同公司」的岗位
        # [本质] url 主键只能挡「同一个链接」。Boss 上换个招聘人/换次发布
        #        就会给个新 job_detail id，于是同一个岗位每隔几天换个链接
        #        重新排队，群里看到的是重复内容。标题+公司是业务唯一性，
        #        但要归一化后比（空格/标点/公司后缀都会抖）
        # [后果] days<=0 时关闭该规则；只查最近 N 天，不拖慢长历史下的查询
        """
        if days <= 0:
            return False
        key_title = _norm(title)
        if not key_title:
            return False
        key_company = _norm_company(company)
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        rows = self._conn.execute(
            "SELECT title, company FROM jobs WHERE created_at >= ?", (cutoff,)
        ).fetchall()
        for row in rows:
            if _norm(row["title"]) != key_title:
                continue
            if not key_company:
                return True
            db_company = _norm_company(row["company"])
            if db_company and (db_company == key_company
                               or db_company in key_company
                               or key_company in db_company):
                return True
        return False

    def save(self, url: str, title: str, company: str, payload: dict) -> bool:
        """
        # [表面] 入库，已存在则忽略
        # [本质] INSERT OR IGNORE 依赖 url 主键，比先查后插少一次竞态
        # [后果] 返回 True 表示新入库
        """
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO jobs (url, title, company, payload, status, created_at)"
            " VALUES (?, ?, ?, ?, 'pending', ?)",
            (url, title, company, json.dumps(payload, ensure_ascii=False), _now()),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def pick_pending(self) -> dict | None:
        """
        # [表面] 取最早入库的一条「有料」待推岗位
        # [本质] 队列里混着两类：模型抽成功的（职责/要求齐全）和走兜底的
        #        （只有标题公司，三段式全空）。按入库顺序盲取，就会在某一轮
        #        把兜底那条推出去，群里只看到一张光秃秃的标题卡。
        #        以前的做法是「没有有料的就退回最早那条」，但那等于把一张
        #        「暂无详细描述」的空卡当成本日推荐，不如去历史里轮换一条好岗
        # [后果] 队列里没有有料条目时返回 None，由 push 走 pick_rotate；
        #        空壳条目留在库里等 purge 清掉后重抓
        """
        rows = self._conn.execute(
            "SELECT * FROM jobs WHERE status = 'pending' ORDER BY created_at ASC"
        ).fetchall()
        for row in rows:
            rec = self._row_to_dict(row)
            info = rec.get("info") or {}
            if info.get("responsibilities") or info.get("requirements"):
                return rec
        return None

    def purge_empty_pending(self) -> int:
        """
        # [表面] 删掉「职责与要求都空」的 pending 条目
        # [本质] 这类条目是详情页配额被老岗占住时抽出来的空壳。它有两个害处：
        #        既不值得推（推出去就是一张「暂无详细描述」的卡），
        #        又因为 url 已在表里，让同一个岗位永远不会再被抓取和重新抽取。
        #        删掉 = 解除对该 url 的封锁，下一轮重新进详情页、重新抽
        # [后果] 返回清掉的条数；pushed 的历史条目一律不动（历史是轮换素材）
        """
        rows = self._conn.execute(
            "SELECT url, payload FROM jobs WHERE status = 'pending'"
        ).fetchall()
        victims: list[str] = []
        for row in rows:
            try:
                info = json.loads(row["payload"] or "{}")
            except ValueError:
                info = {}
            if not (info.get("responsibilities") or info.get("requirements")):
                victims.append(row["url"])
        for url in victims:
            self._conn.execute(
                "DELETE FROM jobs WHERE url = ? AND status = 'pending'", (url,)
            )
        if victims:
            self._conn.commit()
        return len(victims)

    def pick_rotate(self, cooldown_hours: float = 6) -> dict | None:
        """
        # [表面] 没有新岗位时，从历史里挑最久没推的一条
        # [本质] Boss 的岗位池几天才换一批，一直等新的会让群里断更；
        #        cooldown 挡住「刚推完又推同一条」
        # [后果] 岗位推荐永远不断更，但不会短时间重复
        """
        cutoff = (datetime.now() - timedelta(hours=cooldown_hours)).strftime("%Y-%m-%d %H:%M:%S")
        cur = self._conn.execute(
            "SELECT * FROM jobs WHERE status = 'pushed' AND (pushed_at IS NULL OR pushed_at <= ?)"
            " ORDER BY pushed_at ASC LIMIT 1",
            (cutoff,),
        )
        row = cur.fetchone()
        return self._row_to_dict(row) if row else None

    def mark_pushed(self, url: str) -> None:
        """推送成功后落状态，防止下轮重复。"""
        self._conn.execute(
            "UPDATE jobs SET status = 'pushed', pushed_at = ? WHERE url = ?", (_now(), url)
        )
        self._conn.commit()

    def stats(self) -> dict:
        """计数，用于运行末尾汇报。"""
        cur = self._conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
        data = {row["status"]: row["n"] for row in cur.fetchall()}
        return {"pending": data.get("pending", 0), "pushed": data.get("pushed", 0)}

    @staticmethod
    def _row_to_dict(row) -> dict:
        item = dict(row)
        try:
            item["info"] = json.loads(item.get("payload") or "{}")
        except ValueError:
            item["info"] = {}
        return item
