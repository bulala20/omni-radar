"""确定性评分、RRF 多维融合排序与跨源交叉验证（借鉴 last30days & profit-radar）。

核心原则：把可确定的排序、过滤、时间衰减、跨源验证全交给代码，
先筛出 Top 高潜候选再送 LLM 精排，从源头控 Token 成本并抑制幻觉。
"""
from __future__ import annotations

import math
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .collectors import RawItem

ACTIONABLE_PATTERNS = [
    r"实操", r"教程", r"复盘", r"开源", r"架构", r"工作流", r"方法论", r"拆解",
    r"变现", r"踩坑", r"最佳实践", r"SOP", r"RAG", r"Wiki", r"Agent", r"MCP",
    r"playbook", r"workflow", r"open[- ]source", r"benchmark", r"production",
]
COMMERCIAL_PATTERNS = [
    r"\$\d", r"\brevenue\b", r"\bmrr\b", r"\barr\b", r"月入", r"营收", r"获客",
    r"客服", r"投放", r"运营", r"自动化", r"降本", r"提效", r"电商", r"游戏",
]
NOISE_PATTERNS = [
    r"快讯", r"股价", r"收盘", r"早报", r"任命", r"辟谣", r"盘中", r"涨停",
]

MEDIA_KWS = [
    "自媒体", "小红书", "抖音", "短视频", "直播", "投放", "运营", "涨粉",
    "私域", "内容", "爆款", "变现", "游戏", "客服", "电商", "增长",
]
AI_KWS = [
    "ai", "大模型", "llm", "agent", "智能体", "rag", "wiki", "mcp", "prompt",
    "claude", "openai", "gemini", "deepseek", "工作流", "开源", "模型", "python",
]

_URL_RE = re.compile(r"https?://\S+")
_TRAILING = ").,;>]'\""


@dataclass
class ScoredItem:
    item: RawItem
    seen_count: int = 1
    is_new: bool = True
    pre_score: float = 0.0
    rrf_score: float = 0.0
    channel: str = "ai"
    grade: str = "B"
    reason: str = ""
    digest: str = ""
    cross_sources: int = 1
    signals: list[str] = field(default_factory=list)


def _match_count(patterns: list[str], text: str) -> int:
    return sum(1 for p in patterns if re.search(p, text, re.I))


def route_channel(item: RawItem) -> str:
    if item.channel_hint in ("ai", "media", "industry"):
        return item.channel_hint
    text = f"{item.title} {item.summary}".lower()
    m_hits = sum(1 for kw in MEDIA_KWS if kw in text)
    a_hits = sum(1 for kw in AI_KWS if kw in text)
    if m_hits > a_hits:
        return "media"
    return "ai" if a_hits > 0 else "industry"


def extract_domains(item: RawItem) -> set[str]:
    """提取条目的主域名及摘要中引用的外部域名，用于跨源交叉验证。"""
    urls = [u.rstrip(_TRAILING) for u in _URL_RE.findall(item.summary or "")]
    if item.url and item.url.startswith("http"):
        urls.append(item.url)
    domains: set[str] = set()
    for u in urls:
        host = urllib.parse.urlparse(u).netloc.lower().replace("www.", "")
        if host and host not in {
            "github.com", "news.ycombinator.com", "juejin.cn", "mp.weixin.qq.com",
            "example.com", "localhost", "127.0.0.1",
        }:
            domains.add(host)
    return domains


def cross_validate_domains(items: list[RawItem]) -> list[dict[str, Any]]:
    """跨源域名交叉验证：同一目标域名在 >=2 个独立来源出现，代表高置信度热点。"""
    by_domain: dict[str, dict[str, Any]] = {}
    for it in items:
        for d in extract_domains(it):
            entry = by_domain.setdefault(d, {"domain": d, "items": 0, "sources": set()})
            entry["items"] += 1
            entry["sources"].add(it.source)
    validated = [
        {"domain": e["domain"], "items": e["items"], "sources": sorted(e["sources"])}
        for e in by_domain.values()
        if len(e["sources"]) >= 2 or e["items"] >= 3
    ]
    validated.sort(key=lambda x: (-len(x["sources"]), -x["items"], x["domain"]))
    return validated


def recency_hours(iso_str: str) -> float:
    if not iso_str:
        return 36.0
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        delta = (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
        return max(0.0, delta)
    except ValueError:
        return 36.0


def heuristic_grade(scored: ScoredItem) -> tuple[str, str]:
    """确定性规则分级（既用于无 API Key 模式，也作为 LLM 异常时的优雅降级兜底）。"""
    text = f"{scored.item.title} {scored.item.summary}"
    act = _match_count(ACTIONABLE_PATTERNS, text)
    com = _match_count(COMMERCIAL_PATTERNS, text)
    noise = _match_count(NOISE_PATTERNS, text)
    engagement = sum(v for v in (scored.item.metrics or {}).values() if isinstance(v, (int, float)))

    # 优先过滤纯噪音快讯，防止因跨源域名误抬级
    if noise >= 1 and act == 0 and com == 0 and engagement < 20:
        return "C", "常规快讯/低实操密度资讯（规则降级评定）"
    if (act >= 2 and (com >= 1 or engagement >= 50)) or scored.pre_score >= 8.5:
        return "S", "含可复用实操/开源架构信号且关注度高（规则降级评定）"
    if act >= 1 or com >= 1 or engagement >= 20 or scored.cross_sources >= 2:
        return "A", "具行业方法论或跨源热度信号，值得跟进（规则降级评定）"
    return "B", "一般行业资讯（规则降级评定）"


def score_and_fuse(
    items: list[RawItem],
    seen_map: dict[tuple[str, str], tuple[bool, int]],
) -> tuple[list[ScoredItem], list[dict[str, Any]]]:
    """执行启发式粗筛打分 + 三路 RRF（倒数排名融合）排序。"""
    validated = cross_validate_domains(items)
    domain_source_cnt = {v["domain"]: len(v["sources"]) for v in validated}

    scored_list: list[ScoredItem] = []
    for it in items:
        is_new, seen_count = seen_map.get((it.source, it.external_id), (True, 1))
        text = f"{it.title} {it.summary}"
        act = _match_count(ACTIONABLE_PATTERNS, text)
        com = _match_count(COMMERCIAL_PATTERNS, text)
        noise = _match_count(NOISE_PATTERNS, text)

        engagement = sum(v for v in (it.metrics or {}).values() if isinstance(v, (int, float)))
        traffic = math.log10(1.0 + max(0.0, engagement))
        persistence = math.log2(seen_count) if seen_count > 1 else 0.0
        cross_cnt = max([1] + [domain_source_cnt.get(d, 1) for d in extract_domains(it)])
        freshness_bonus = 2.0 / (1.0 + recency_hours(it.published) / 24.0)

        pre = (
            2.2 * act
            + 1.6 * com
            + 1.5 * traffic
            + 1.0 * persistence
            + 1.8 * (cross_cnt - 1)
            + freshness_bonus
            - 1.2 * noise
        )

        signals: list[str] = []
        if act:
            signals.append(f"实操/架构×{act}")
        if com:
            signals.append(f"业务/变现×{com}")
        if engagement >= 10:
            signals.append(f"社区热度:{int(engagement)}")
        if seen_count > 1:
            signals.append(f"持续出现{seen_count}次")
        if cross_cnt >= 2:
            signals.append(f"跨{cross_cnt}源验证")

        sc = ScoredItem(
            item=it,
            seen_count=seen_count,
            is_new=is_new,
            pre_score=round(pre, 2),
            channel=route_channel(it),
            cross_sources=cross_cnt,
            signals=signals,
        )
        sc.grade, sc.reason = heuristic_grade(sc)
        sc.digest = (it.summary[:60] + "…") if len(it.summary) > 60 else (it.summary or it.title)
        scored_list.append(sc)

    # 三路 RRF 融合：内容价值分 + 社区互动量 + 时间新鲜度（k=60 标准常数）
    k = 60.0
    rank_value = {id(s): idx + 1 for idx, s in enumerate(sorted(scored_list, key=lambda x: x.pre_score, reverse=True))}
    rank_engage = {
        id(s): idx + 1
        for idx, s in enumerate(
            sorted(scored_list, key=lambda x: sum((x.item.metrics or {}).values()), reverse=True)
        )
    }
    rank_fresh = {
        id(s): idx + 1
        for idx, s in enumerate(sorted(scored_list, key=lambda x: recency_hours(x.item.published)))
    }

    for sc in scored_list:
        sc.rrf_score = round(
            0.50 / (k + rank_value[id(sc)])
            + 0.30 / (k + rank_engage[id(sc)])
            + 0.20 / (k + rank_fresh[id(sc)]),
            6,
        )

    scored_list.sort(key=lambda x: (x.rrf_score, x.pre_score), reverse=True)
    return scored_list, validated
