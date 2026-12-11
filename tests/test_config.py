# -*- coding: utf-8 -*-
"""core.config：路径解析 + 环境变量覆盖 + 必填校验。"""
from __future__ import annotations

import pytest

from news_ai_job.core.config import load_config
from news_ai_job.core.errors import ConfigError
from news_ai_job.core.paths import PROJECT_ROOT

BASE = """
webhook_url: "https://open.feishu.cn/open-apis/bot/v2/hook/xxx"
llm:
  base_url: "http://127.0.0.1:8000/v1"
  api_key: "from-yaml"
  model: "m"
storage:
  db_path: "data/test.db"
logging:
  dir: "logs"
"""


def _write(tmp_path, text: str):
    p = tmp_path / "config.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_relative_paths_resolve_to_project_root(tmp_path):
    from pathlib import Path

    cfg = load_config(_write(tmp_path, BASE))
    db_path = Path(cfg["storage"]["db_path"])
    assert db_path.is_absolute()
    # 相对路径按项目根解析，而不是按 cwd
    assert db_path.parent == PROJECT_ROOT / "data"
    assert db_path.name == "test.db"


def test_env_overrides_yaml(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "from-env")
    cfg = load_config(_write(tmp_path, BASE))
    assert cfg["llm"]["api_key"] == "from-env"


def test_missing_webhook_raises(tmp_path):
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, 'llm:\n  base_url: "x"\n  model: "m"\n'))


def test_missing_file_raises(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yaml")
