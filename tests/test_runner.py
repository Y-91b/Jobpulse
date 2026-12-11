# -*- coding: utf-8 -*-
"""pipeline.runner：只测「挑哪条记录推」这类不联网的编排逻辑。"""
from __future__ import annotations

import json

from news_ai_job.pipeline import runner
from news_ai_job.storage.db import JobStore


def test_push_dry_run_writes_card_and_keeps_pending(tmp_path, capsys):
    store = JobStore(str(tmp_path / "t.db"))
    try:
        store.save(
            "u1",
            "AI 工程师",
            "某公司",
            {"job_title": "AI 工程师", "responsibilities": ["负责训练"], "compensation": "30-50K"},
        )
        out_dir = tmp_path / "logs"
        cfg = {"logging": {"dir": str(out_dir)}, "push": {"cooldown_hours": 6}}
        result = runner.push(cfg, store, dry_run=True)

        assert result["ok"] is True and result["dry_run"] is True
        assert list(out_dir.glob("card_dryrun_job_*.json"))
        printed = json.loads(capsys.readouterr().out)
        assert printed["header"]["template"] == "blue"
        # dry-run 不能改状态，否则这条岗位就永远推不出去了
        assert store.stats()["pushed"] == 0
    finally:
        store.close()


def test_push_without_any_record(tmp_path):
    store = JobStore(str(tmp_path / "t.db"))
    try:
        cfg = {"logging": {"dir": str(tmp_path)}, "push": {"cooldown_hours": 6}}
        assert runner.push(cfg, store)["reason"] == "no_record"
    finally:
        store.close()
