# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] core/config.py
[职责] 读 config/config.yaml，做最小校验，并把相对路径钉到项目根。
        环境变量优先于 yaml（部署时密钥走 .env，不落配置文件）。
=====================================================================
"""
from __future__ import annotations

import os
from pathlib import Path

import yaml

from news_ai_job.core.errors import ConfigError
from news_ai_job.core.paths import DEFAULT_CONFIG, PROJECT_ROOT, resolve_path

# [表面] 环境变量 -> (yaml 内路径)
# [本质] 部署时不该把 key/secret 写在配置文件里；容器/服务器用 env 注入，
#        本地没设 env 就退回 yaml，两种跑法共用一套代码
# [后果] .env.example 与配置字段一一对应，改部署方式不用改代码
ENV_OVERRIDES = {
    "LLM_BASE_URL": ("llm", "base_url"),
    "LLM_API_KEY": ("llm", "api_key"),
    "LLM_MODEL": ("llm", "model"),
    "FEISHU_WEBHOOK_URL": (None, "webhook_url"),
    "FEISHU_WEBHOOK_SECRET": (None, "webhook_secret"),
    "FEISHU_APP_ID": ("feishu_app", "app_id"),
    "FEISHU_APP_SECRET": ("feishu_app", "app_secret"),
    # [为什么 Cookie 也走 env] 它是等价于账号密码的登录凭据，且有效期只有几天，
    #   绝不能进公开仓库的 config.yaml；放 .env 里换一次值就重新部署即可
    "BOSS_COOKIE": ("job_source", "cookie"),
}


def load_config(path: str | Path | None = None) -> dict:
    """读 YAML -> dict；env 覆盖 -> 校验必填项 -> 相对路径转绝对路径。"""
    _load_dotenv()
    cfg_path = Path(path) if path else DEFAULT_CONFIG
    if not cfg_path.exists():
        raise ConfigError(f"配置文件不存在: {cfg_path}")

    with cfg_path.open("r", encoding="utf-8") as fp:
        data = yaml.safe_load(fp) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件格式不对，顶层必须是映射: {cfg_path}")

    _apply_env(data)

    if not str(data.get("webhook_url") or "").strip():
        raise ConfigError("缺少 webhook_url（config.yaml 或 FEISHU_WEBHOOK_URL）")
    llm = data.get("llm") or {}
    for key in ("base_url", "model"):
        if not str(llm.get(key) or "").strip():
            raise ConfigError(f"缺少 llm.{key}")

    storage = data.setdefault("storage", {})
    storage["db_path"] = str(resolve_path(storage.get("db_path"), "data/news_ai_job.db"))

    logging_cfg = data.setdefault("logging", {})
    logging_cfg["dir"] = str(resolve_path(logging_cfg.get("dir"), "logs"))

    data["project_dir"] = str(PROJECT_ROOT)
    data["config_path"] = str(cfg_path)
    return data


def _apply_env(data: dict) -> None:
    """按 ENV_OVERRIDES 把环境变量写回配置树；未设置的环境变量不动。"""
    for env_key, (section, field) in ENV_OVERRIDES.items():
        value = os.environ.get(env_key)
        if not value:
            continue
        if section is None:
            data[field] = value
        else:
            data.setdefault(section, {})[field] = value


def _load_dotenv() -> None:
    """
    # [表面] 项目根有 .env 就载入
    # [本质] 部署时密钥走真实环境变量，本地开发用 .env；override=False
    #        保证「已在环境里的值」优先级更高，不会被文件覆盖。
    #        SKIP_DOTENV=1 供测试隔离：否则工作目录里真实的 .env 会渗进
    #        临时配置，让「缺 webhook 应报错」这类用例永远不触发
    # [后果] 同一份代码在本地与服务器上都按预期取值，测试结果不随本机 .env 漂移
    """
    if os.environ.get("SKIP_DOTENV") == "1":
        return
    env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(env_file, override=False)
