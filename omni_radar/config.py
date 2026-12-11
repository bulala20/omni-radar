"""统一配置加载模块：支持 config.json 与环境变量覆盖，严禁在代码中硬编码密钥。"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class LLMConfig:
    """分层多模型路由配置（按成本与任务复杂度路由，缺失 Key 时优雅降级）。"""
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    # 初筛/批量评级用高性价比模型（如 gpt-4o-mini / deepseek-chat）
    fast_model: str = "gpt-4o-mini"
    # 深度拆解/LLM Wiki 编译用强推理模型
    strong_model: str = "gpt-4o-mini"
    timeout: int = 45
    batch_size: int = 20
    # 成本估算单价（元 / 百万 Token，用于每日成本账单统计）
    input_price_per_m: float = 1.0
    output_price_per_m: float = 4.0

    @property
    def available(self) -> bool:
        return bool(self.api_key)


@dataclass
class NotifyConfig:
    """多渠道增量推送配置（飞书 / 企业微信 / 钉钉 Webhook）。"""
    feishu_webhook: str = ""
    wecom_webhook: str = ""
    dingtalk_webhook: str = ""
    min_grade: str = "A"  # 仅推送 S / A 级高价值情报，避免群聊噪音
    max_items_per_push: int = 10
    dry_run: bool = False


@dataclass
class StorageConfig:
    """存储层配置：默认零配置 SQLite；设置 MYSQL_DSN 自动切换 MySQL。"""
    sqlite_path: Path = field(default_factory=lambda: PROJECT_ROOT / "data" / "omni_radar.db")
    mysql_dsn: str = ""  # 形如 mysql://user:pass@host:3306/omni_radar


@dataclass
class AppConfig:
    """OmniRadar 全局运行配置。"""
    lookback_days: int = 3
    max_workers: int = 8
    simhash_distance: int = 4
    top_n_llm: int = 40
    max_wiki_per_run: int = 5
    keywords: list[str] = field(default_factory=list)
    rss_feeds: list[dict[str, str]] = field(default_factory=list)
    enable_aihot: bool = True
    enable_hackernews: bool = True
    enable_github: bool = True
    enable_juejin: bool = True
    llm: LLMConfig = field(default_factory=LLMConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    data_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data")
    site_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "site")
    wiki_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "wiki")


def _load_dotenv(env_path: Path) -> None:
    """零依赖读取 .env 文件（仅填充未在系统环境中定义的变量）。"""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def load_config(config_path: str | Path | None = None) -> AppConfig:
    """加载配置文件并应用环境变量覆盖。"""
    _load_dotenv(PROJECT_ROOT / ".env")

    candidates = [
        Path(config_path) if config_path else None,
        PROJECT_ROOT / "config.json",
        PROJECT_ROOT / "config.example.json",
    ]
    raw: dict[str, Any] = {}
    for p in candidates:
        if p and p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            break

    sources = raw.get("sources", {})
    llm_raw = raw.get("llm", {})
    notify_raw = raw.get("notify", {})

    llm = LLMConfig(
        base_url=os.environ.get("RADAR_BASE_URL", llm_raw.get("base_url", "https://api.openai.com/v1")).rstrip("/"),
        api_key=os.environ.get("RADAR_API_KEY", "").strip(),
        fast_model=os.environ.get("RADAR_FAST_MODEL", llm_raw.get("fast_model", "gpt-4o-mini")),
        strong_model=os.environ.get("RADAR_STRONG_MODEL", llm_raw.get("strong_model", "gpt-4o-mini")),
        timeout=int(os.environ.get("RADAR_LLM_TIMEOUT", llm_raw.get("timeout", 45))),
        batch_size=int(llm_raw.get("batch_size", 20)),
        input_price_per_m=float(llm_raw.get("input_price_per_m", 1.0)),
        output_price_per_m=float(llm_raw.get("output_price_per_m", 4.0)),
    )

    notify = NotifyConfig(
        feishu_webhook=os.environ.get("FEISHU_WEBHOOK_URL", "").strip(),
        wecom_webhook=os.environ.get("WECOM_WEBHOOK_URL", "").strip(),
        dingtalk_webhook=os.environ.get("DINGTALK_WEBHOOK_URL", "").strip(),
        min_grade=str(notify_raw.get("min_grade", "A")).upper(),
        max_items_per_push=int(notify_raw.get("max_items_per_push", 10)),
        dry_run=os.environ.get("RADAR_NOTIFY_DRY_RUN", "").lower() in ("1", "true", "yes"),
    )

    sqlite_env = os.environ.get("RADAR_SQLITE_PATH", "").strip()
    storage = StorageConfig(
        sqlite_path=Path(sqlite_env) if sqlite_env else PROJECT_ROOT / "data" / "omni_radar.db",
        mysql_dsn=os.environ.get("MYSQL_DSN", "").strip(),
    )

    return AppConfig(
        lookback_days=int(raw.get("lookback_days", 3)),
        max_workers=int(raw.get("max_workers", 8)),
        simhash_distance=int(raw.get("simhash_distance", 4)),
        top_n_llm=int(raw.get("top_n_llm", 40)),
        max_wiki_per_run=int(raw.get("max_wiki_per_run", 5)),
        keywords=list(raw.get("keywords", ["AI agent", "LLM workflow", "RAG"])),
        rss_feeds=list(raw.get("rss_feeds", [])),
        enable_aihot=bool(sources.get("aihot", True)),
        enable_hackernews=bool(sources.get("hackernews", True)),
        enable_github=bool(sources.get("github", True)),
        enable_juejin=bool(sources.get("juejin", True)),
        llm=llm,
        notify=notify,
        storage=storage,
    )
