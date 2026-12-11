"""三层去重引擎（借鉴 ai-news-brief 的 SimHash 语义去重思路，纯标准库实现）。

Layer 1: URL 规范化去重（去除 utm_* 等追踪参数）
Layer 2: 标题去标点归一去重
Layer 3: 64-bit SimHash（中文 bi-gram + 英文词特征），默认汉明距离 <= 4 判定同事件不同标题重复
"""
from __future__ import annotations

import hashlib
import re
import urllib.parse
from dataclasses import dataclass

from .collectors import RawItem

_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "spm", "from", "ref"}
_NON_WORD_RE = re.compile(r"[^\w\u4e00-\u9fff]+")
_EN_WORD_RE = re.compile(r"[a-z0-9]{2,}")
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def canonicalize_url(url: str) -> str:
    """剔除营销追踪参数并统一斜杠，避免同一篇文章被当成不同链接。"""
    url = (url or "").strip()
    if not url or url == "#":
        return ""
    parsed = urllib.parse.urlsplit(url)
    query_pairs = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    clean_query = urllib.parse.urlencode(sorted(query_pairs))
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, clean_query, ""))


def normalize_title(title: str) -> str:
    return _NON_WORD_RE.sub("", (title or "").lower())


def _tokenize_for_simhash(text: str) -> list[str]:
    """中英文混合切分：英文按词切，中文按 bi-gram 切分以捕捉相近表达。"""
    low = (text or "").lower()
    tokens = _EN_WORD_RE.findall(low)
    for run in _ZH_RUN_RE.findall(low):
        if len(run) == 1:
            tokens.append(run)
        else:
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
    return tokens


def simhash64(text: str) -> int:
    """计算文本的 64 位 SimHash 指纹。"""
    tokens = _tokenize_for_simhash(text)
    if not tokens:
        return 0
    weights = [0] * 64
    for tok in tokens:
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "big")
        for bit in range(64):
            if (h >> bit) & 1:
                weights[bit] += 1
            else:
                weights[bit] -= 1
    fp = 0
    for bit in range(64):
        if weights[bit] > 0:
            fp |= 1 << bit
    return fp


def hamming_distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def jaccard_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    """计算中文 bi-gram + 英文词集合的 Jaccard 相似度，弥补短标题 SimHash 方差。"""
    if not tokens_a or not tokens_b:
        return 0.0
    inter = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    return inter / union if union else 0.0


@dataclass
class DedupReport:
    unique_items: list[RawItem]
    raw_count: int
    dropped_url: int = 0
    dropped_title: int = 0
    dropped_simhash: int = 0

    @property
    def dropped_total(self) -> int:
        return self.dropped_url + self.dropped_title + self.dropped_simhash


def deduplicate(items: list[RawItem], max_hamming: int = 6, min_jaccard: float = 0.58) -> DedupReport:
    """按三层漏斗执行去重；重复时优先保留信息更完整/互动量更高的条目。"""
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    seen_fps: list[tuple[int, set[str]]] = []  # (fingerprint, token_set)

    # 先按互动量与摘要完整度降序，保证保留质量更高的那一条
    ordered = sorted(
        items,
        key=lambda x: (sum(x.metrics.values()) if x.metrics else 0, len(x.summary)),
        reverse=True,
    )

    rep = DedupReport(unique_items=[], raw_count=len(items))
    for it in ordered:
        canon = canonicalize_url(it.url)
        if canon and canon in seen_urls:
            rep.dropped_url += 1
            continue

        norm_t = normalize_title(it.title)[:48]
        if not norm_t or norm_t in seen_titles:
            rep.dropped_title += 1
            continue

        tok_set = set(_tokenize_for_simhash(it.title))
        fp = simhash64(f"{it.title} {it.summary[:80]}")
        is_near_dup = False
        if len(tok_set) >= 6:
            for prev_fp, prev_toks in seen_fps:
                if len(prev_toks) < 6:
                    continue
                if hamming_distance(fp, prev_fp) <= max_hamming or jaccard_similarity(tok_set, prev_toks) >= min_jaccard:
                    is_near_dup = True
                    break
        if is_near_dup:
            rep.dropped_simhash += 1
            continue

        if canon:
            seen_urls.add(canon)
        seen_titles.add(norm_t)
        seen_fps.append((fp, tok_set))
        rep.unique_items.append(it)

    return rep
