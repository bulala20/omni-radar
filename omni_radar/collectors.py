"""多源并发数据采集层（V4.5）。

继承并重构原 V1(intl-digests) / V2(ai-radar) / V3(profit-radar) 的采集容错经验：
1. ThreadPoolExecutor 并发采集多信源，大幅缩短任务耗时；
2. 指数退避重试 + 单源异常完全隔离（单源 403/超时绝不中断主流程）；
3. 中文 RSS 双编码回退（UTF-8 / GB18030）+ 控制字符/非法实体清理 + 坏 XML 正则兜底提取；
4. 统一输出标准化 RawItem，接入官方 RSS、AI HOT、Hacker News、GitHub Trending、掘金等。
"""
from __future__ import annotations

import concurrent.futures
import gzip
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree as ET

from .config import AppConfig

BEIJING = timezone(timedelta(hours=8))
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 OmniRadar/4.5"
)
HTTP_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json,application/xml,text/xml,text/html;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, identity",
    "Cache-Control": "no-cache",
}

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BAD_ENT_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#)")
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


@dataclass
class RawItem:
    """全流水线统一标准化数据契约。"""
    source: str
    external_id: str
    title: str
    url: str
    summary: str = ""
    published: str = ""  # UTC ISO 8601
    pub_label: str = ""
    channel_hint: str = "auto"  # ai / industry / media / auto
    metrics: dict[str, int | float] = field(default_factory=dict)


@dataclass
class CollectResult:
    """采集汇总结果，包含可观测统计与错误列表。"""
    items: list[RawItem] = field(default_factory=list)
    source_stats: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    elapsed_sec: float = 0.0


def now_beijing() -> datetime:
    return datetime.now(BEIJING)


def today_str() -> str:
    return now_beijing().strftime("%Y-%m-%d")


def fmt_beijing(iso_str: str | None) -> str:
    """将 ISO 8601 时间转换为可读北京时间标签。"""
    if not iso_str:
        return ""
    try:
        s = iso_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        bj = dt.astimezone(BEIJING)
        return f"{bj.month}月{bj.day}日 {WEEKDAYS[bj.weekday()]} {bj.strftime('%H:%M')}"
    except Exception:
        return (iso_str or "")[:16].replace("T", " ")


def strip_html(text: str) -> str:
    cleaned = _TAG_RE.sub(" ", text or "")
    cleaned = html.unescape(cleaned)
    return _WS_RE.sub(" ", cleaned).strip()


def parse_pub_date(raw: str) -> tuple[str, str]:
    """解析多种 RSS/API 日期格式，返回 (UTC_ISO, 北京时间标签)。"""
    raw = (raw or "").strip()
    if not raw:
        return "", ""
    dt: datetime | None = None
    try:
        dt = parsedate_to_datetime(raw)
    except Exception:
        pass
    if dt is None:
        for fmt in (
            "%Y-%m-%dT%H:%M:%S%z",
            "%Y-%m-%dT%H:%M:%SZ",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
        ):
            try:
                dt = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return "", raw[:16]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    iso = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return iso, fmt_beijing(iso)


def http_get(url: str, timeout: int = 18, retries: int = 2, extra_headers: dict[str, str] | None = None) -> bytes:
    """带指数退避重试的 HTTP GET，自动解压 gzip。"""
    headers = dict(HTTP_HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
                if data.startswith(b"\x1f\x8b"):
                    data = gzip.decompress(data)
                return data
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    assert last_err is not None
    raise last_err


def decode_tolerant(payload: bytes) -> str:
    """双编码回退解码，兼容国内老旧 GBK/GB18030 站点。"""
    for enc in ("utf-8", "gb18030"):
        try:
            return payload.decode(enc)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", errors="replace")


def _cdata_unwrap(s: str) -> str:
    s = s.strip()
    if s.startswith("<![CDATA[") and s.endswith("]]>"):
        return s[9:-3]
    return s


def parse_rss_xml(raw_xml: str, source_name: str, channel_hint: str = "auto", limit: int = 25) -> list[RawItem]:
    """容错解析 RSS 2.0 / Atom；遇到残缺 XML 时自动启用正则兜底提取。"""
    cleaned = _CTRL_RE.sub("", raw_xml)
    cleaned = _BAD_ENT_RE.sub("&amp;", cleaned)
    cleaned = re.sub(r"<!DOCTYPE[^>]*>", "", cleaned, flags=re.I)

    items: list[RawItem] = []
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError:
        return _regex_fallback_rss(cleaned, source_name, channel_hint, limit)

    rss_items = root.findall(".//item")
    if rss_items:
        for it in rss_items[:limit]:
            title = strip_html(it.findtext("title") or "")
            link = (it.findtext("link") or "").strip()
            desc = strip_html(it.findtext("description") or "")
            iso, label = parse_pub_date(it.findtext("pubDate") or "")
            if title:
                items.append(RawItem(
                    source=source_name,
                    external_id=link or title[:80],
                    title=title,
                    url=link or "#",
                    summary=desc[:500],
                    published=iso,
                    pub_label=label,
                    channel_hint=channel_hint,
                ))
        return items

    ns = {"a": "http://www.w3.org/2005/Atom"}
    for entry in root.findall(".//a:entry", ns)[:limit]:
        title = strip_html(entry.findtext("a:title", default="", namespaces=ns) or "")
        link_el = entry.find("a:link", ns)
        link = link_el.get("href", "").strip() if link_el is not None else ""
        desc = strip_html(
            entry.findtext("a:summary", default="", namespaces=ns)
            or entry.findtext("a:content", default="", namespaces=ns)
            or ""
        )
        pub_raw = (
            entry.findtext("a:updated", default="", namespaces=ns)
            or entry.findtext("a:published", default="", namespaces=ns)
            or ""
        )
        iso, label = parse_pub_date(pub_raw)
        if title:
            items.append(RawItem(
                source=source_name,
                external_id=link or title[:80],
                title=title,
                url=link or "#",
                summary=desc[:500],
                published=iso,
                pub_label=label,
                channel_hint=channel_hint,
            ))
    return items


def _regex_fallback_rss(raw: str, source_name: str, channel_hint: str, limit: int) -> list[RawItem]:
    """坏 XML 正则兜底解析：保留原 ai-radar 的关键容错逻辑。"""
    items: list[RawItem] = []
    blocks = re.findall(r"<item\b[^>]*>(.*?)</item>", raw, re.S | re.I)
    for block in blocks[:limit]:
        def _field(tag: str) -> str:
            m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", block, re.S | re.I)
            return _cdata_unwrap(m.group(1)) if m else ""

        title = strip_html(_field("title"))
        link = _field("link").strip()
        desc = strip_html(_field("description"))
        iso, label = parse_pub_date(_field("pubDate"))
        if title:
            items.append(RawItem(
                source=source_name,
                external_id=link or title[:80],
                title=title,
                url=link or "#",
                summary=desc[:500],
                published=iso,
                pub_label=label,
                channel_hint=channel_hint,
            ))
    return items


def _collect_single_rss(feed_cfg: dict[str, str], lookback_days: int) -> tuple[str, list[RawItem], str | None]:
    url = feed_cfg["url"]
    name = feed_cfg["name"]
    hint = feed_cfg.get("channel", "auto")
    try:
        raw = decode_tolerant(http_get(url, timeout=18, retries=2))
        items = parse_rss_xml(raw, source_name=name, channel_hint=hint, limit=25)
        items = _filter_by_days(items, lookback_days)
        return name, items, None
    except Exception as e:
        return name, [], f"RSS[{name}] 采集失败: {e}"


def _collect_aihot(days: int = 2) -> tuple[str, list[RawItem], str | None]:
    """对接 AI HOT 公开日报 API（继承自 intl-digests / ai-radar）。"""
    items: list[RawItem] = []
    today = now_beijing().date()
    errs: list[str] = []
    for i in range(days):
        d = (today - timedelta(days=i)).strftime("%Y-%m-%d")
        url = f"https://aihot.virxact.com/api/public/daily/{d}"
        try:
            data = json.loads(http_get(url, timeout=15, retries=2).decode("utf-8"))
        except Exception as e:
            errs.append(f"{d}: {e}")
            continue
        iso, label = parse_pub_date(data.get("generatedAt", f"{d}T00:00:00Z"))
        for sec in data.get("sections", []):
            for it in sec.get("items", []):
                title = strip_html(it.get("title", ""))
                link = (it.get("sourceUrl") or "").strip()
                if title:
                    items.append(RawItem(
                        source=f"AIHOT·{it.get('sourceName', 'AI')}",
                        external_id=link or title[:80],
                        title=title,
                        url=link or "#",
                        summary=strip_html(it.get("summary", ""))[:500],
                        published=iso,
                        pub_label=label,
                        channel_hint="ai",
                        metrics={"curated": 1},
                    ))
    err_msg = f"AIHOT 部分失败({'; '.join(errs)})" if errs and not items else None
    return "AI HOT API", items, err_msg


def _collect_hackernews(keywords: list[str], days: int) -> tuple[str, list[RawItem], str | None]:
    """Hacker News Algolia 免 Key 社区热度源（继承自 profit-radar & 借鉴 last30days）。"""
    since = int((datetime.now(timezone.utc) - timedelta(days=max(days, 3))).timestamp())
    items: list[RawItem] = []
    seen: set[str] = set()
    errs: list[str] = []
    for kw in keywords[:4]:
        url = "https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode({
            "query": kw,
            "tags": "story",
            "hitsPerPage": 12,
            "numericFilters": f"created_at_i>{since}",
        })
        try:
            data = json.loads(http_get(url, timeout=15, retries=2).decode("utf-8"))
        except Exception as e:
            errs.append(f"{kw}: {e}")
            continue
        for hit in data.get("hits", []):
            oid = str(hit.get("objectID", ""))
            if not oid or oid in seen:
                continue
            seen.add(oid)
            iso, label = parse_pub_date(hit.get("created_at") or "")
            items.append(RawItem(
                source="Hacker News",
                external_id=f"hn:{oid}",
                title=strip_html(hit.get("title") or ""),
                url=hit.get("url") or f"https://news.ycombinator.com/item?id={oid}",
                summary=f"HN 社区热议（{hit.get('points') or 0} 赞 / {hit.get('num_comments') or 0} 评论）",
                published=iso,
                pub_label=label,
                channel_hint="ai",
                metrics={
                    "points": int(hit.get("points") or 0),
                    "comments": int(hit.get("num_comments") or 0),
                },
            ))
    err_msg = f"HN 部分失败({'; '.join(errs)})" if errs and not items else None
    return "Hacker News", items, err_msg


def _collect_github(keywords: list[str], days: int) -> tuple[str, list[RawItem], str | None]:
    """GitHub 近期高增速新仓库采集（继承自 profit-radar）。"""
    since = (datetime.now(timezone.utc) - timedelta(days=max(days, 14))).strftime("%Y-%m-%d")
    items: list[RawItem] = []
    seen: set[str] = set()
    errs: list[str] = []
    for kw in keywords[:3]:
        url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode({
            "q": f"{kw} created:>{since}",
            "sort": "stars",
            "order": "desc",
            "per_page": 8,
        })
        try:
            data = json.loads(
                http_get(url, timeout=15, retries=2, extra_headers={"Accept": "application/vnd.github+json"}).decode("utf-8")
            )
        except Exception as e:
            errs.append(f"{kw}: {e}")
            continue
        for repo in data.get("items", []):
            rid = str(repo.get("id", ""))
            if not rid or rid in seen:
                continue
            seen.add(rid)
            iso, label = parse_pub_date(repo.get("created_at") or "")
            desc = strip_html(repo.get("description") or "")
            items.append(RawItem(
                source="GitHub Trending",
                external_id=f"gh:{rid}",
                title=f"[开源项目] {repo.get('full_name', '')}",
                url=repo.get("html_url") or "#",
                summary=desc[:400],
                published=iso,
                pub_label=label,
                channel_hint="ai",
                metrics={
                    "stars": int(repo.get("stargazers_count") or 0),
                    "forks": int(repo.get("forks_count") or 0),
                },
            ))
    err_msg = f"GitHub 采集失败({'; '.join(errs)})" if errs and not items else None
    return "GitHub Trending", items, err_msg


def _collect_juejin(keywords: list[str]) -> tuple[str, list[RawItem], str | None]:
    """掘金公开技术搜索接口（参考 last30days 中文开发者信源）。"""
    items: list[RawItem] = []
    seen: set[str] = set()
    errs: list[str] = []
    for kw in keywords[:2]:
        url = "https://api.juejin.cn/search_api/v1/search?" + urllib.parse.urlencode({
            "query": kw,
            "id_type": 2,
            "sort_type": 0,
            "period": 1,  # 近一周
            "limit": 10,
            "cursor": "0",
        })
        try:
            data = json.loads(http_get(url, timeout=15, retries=2).decode("utf-8"))
        except Exception as e:
            errs.append(f"{kw}: {e}")
            continue
        for row in data.get("data") or []:
            model = row.get("result_model") or {}
            info = model.get("article_info") or {}
            aid = str(info.get("article_id") or "")
            title = strip_html(info.get("title") or "")
            if not aid or not title or aid in seen:
                continue
            seen.add(aid)
            ctime = int(info.get("ctime") or 0)
            iso = datetime.fromtimestamp(ctime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ctime else ""
            items.append(RawItem(
                source="掘金",
                external_id=f"juejin:{aid}",
                title=title,
                url=f"https://juejin.cn/post/{aid}",
                summary=strip_html(info.get("brief_content") or "")[:400],
                published=iso,
                pub_label=fmt_beijing(iso),
                channel_hint="ai",
                metrics={
                    "likes": int(info.get("digg_count") or 0),
                    "comments": int(info.get("comment_count") or 0),
                    "views": int(info.get("view_count") or 0),
                },
            ))
    err_msg = f"掘金采集失败({'; '.join(errs)})" if errs and not items else None
    return "掘金", items, err_msg


def _filter_by_days(items: list[RawItem], days: int) -> list[RawItem]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    out: list[RawItem] = []
    for it in items:
        if not it.published:
            out.append(it)
            continue
        try:
            dt = datetime.fromisoformat(it.published.replace("Z", "+00:00"))
            if dt >= cutoff:
                out.append(it)
        except ValueError:
            out.append(it)
    return out


def collect_all(cfg: AppConfig) -> CollectResult:
    """并发编排全部活跃采集器，输出采集数据与逐源可观测健康报告。"""
    t0 = time.perf_counter()
    result = CollectResult()
    tasks = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.max_workers) as pool:
        for feed in cfg.rss_feeds:
            tasks.append(pool.submit(_collect_single_rss, feed, cfg.lookback_days))
        if cfg.enable_aihot:
            tasks.append(pool.submit(_collect_aihot, 2))
        if cfg.enable_hackernews:
            tasks.append(pool.submit(_collect_hackernews, cfg.keywords, cfg.lookback_days))
        if cfg.enable_github:
            tasks.append(pool.submit(_collect_github, cfg.keywords, cfg.lookback_days))
        if cfg.enable_juejin:
            tasks.append(pool.submit(_collect_juejin, cfg.keywords))

        for fut in concurrent.futures.as_completed(tasks):
            try:
                src_name, got, err = fut.result()
            except Exception as e:
                result.errors.append(f"采集线程未捕获异常: {e}")
                continue
            result.items.extend(got)
            result.source_stats[src_name] = {
                "count": len(got),
                "ok": err is None,
                "error": err,
            }
            if err:
                result.errors.append(err)

    result.elapsed_sec = round(time.perf_counter() - t0, 2)
    return result
