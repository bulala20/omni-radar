"""LLM Wiki 增量知识沉淀 + 本地轻量化 RAG（BM25）检索问答引擎。

设计思路（融合 Karpathy LLM Wiki 与企业 RAG 混合分层架构）：
1. 写入时编译（LLM Wiki）：把每日 S/A 级高价值情报自动编译沉淀为
   - wiki/notes/YYYY-MM-DD/<slug>.md（单条方法论卡片，带 frontmatter 元数据）
   - wiki/topics/<topic>.md（按主题增量追加的聚合维基页，带时间戳与双向链接）
   - wiki/index.md（全库知识总目录，人机共读，可直接用 Obsidian 打开）
2. 检索时召回（本地 BM25 RAG）：对 wiki/ 与历史记录做零外部依赖 BM25 检索，
   返回带原文出处与相关度评分的 Top-K 证据片段（支持可选 LLM 合成回答）。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .llm_router import LLMRouter
from .ranking import ScoredItem

TOPIC_RULES: list[tuple[str, list[str]]] = [
    ("AI-Agent与工作流", ["agent", "智能体", "工作流", "workflow", "mcp", "orchestrat", "编排", "自动化"]),
    ("RAG与LLM-Wiki知识库", ["rag", "wiki", "知识库", "检索", "向量", "obsidian", "memory", "记忆", "embedding"]),
    ("模型发布与开源生态", ["开源", "github", "模型", "llm", "deepseek", "claude", "gemini", "openai", "benchmark"]),
    ("内容运营与增长变现", ["自媒体", "短视频", "直播", "投放", "运营", "变现", "小红书", "抖音", "客服", "电商", "游戏"]),
]

_TOKEN_RE = re.compile(r"[a-z0-9_+#.-]{2,}|[\u4e00-\u9fff]")


def slugify(title: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "-", (title or "").strip()).strip("-").lower()
    return s[:48] or "untitled"


def classify_topic(sc: ScoredItem) -> str:
    text = f"{sc.item.title} {sc.item.summary} {sc.digest}".lower()
    for topic, kws in TOPIC_RULES:
        if any(kw in text for kw in kws):
            return topic
    return "行业前沿观察"


def _render_rule_note(sc: ScoredItem, topic: str, date_str: str) -> str:
    """无 LLM API Key 时的确定性结构化 Wiki 卡片模板。"""
    signals_str = " / ".join(sc.signals) if sc.signals else "常规信号"
    return (
        f"---\n"
        f"title: \"{sc.item.title.replace('\"', '')}\"\n"
        f"date: {date_str}\n"
        f"grade: {sc.grade}\n"
        f"topic: {topic}\n"
        f"source: {sc.item.source}\n"
        f"url: {sc.item.url}\n"
        f"---\n\n"
        f"# {sc.item.title}\n\n"
        f"> **评级**：`{sc.grade}` ｜ **主题**：[[{topic}]] ｜ **信号**：{signals_str} ｜ **来源**：{sc.item.source}\n\n"
        f"## 核心摘要\n\n{sc.digest or sc.item.summary or sc.item.title}\n\n"
        f"## 评级依据\n\n{sc.reason}\n\n"
        f"## 原文溯源\n\n- 原始链接：{sc.item.url}\n"
    )


def compile_wiki(
    wiki_dir: Path,
    scored_items: list[ScoredItem],
    date_str: str,
    llm_router: LLMRouter | None = None,
    max_notes: int = 5,
) -> dict[str, Any]:
    """将当日 S/A 级情报增量编译进 LLM Wiki 目录，并重建 topics 与总索引 index.md。"""
    notes_dir = wiki_dir / "notes" / date_str
    topics_dir = wiki_dir / "topics"
    notes_dir.mkdir(parents=True, exist_ok=True)
    topics_dir.mkdir(parents=True, exist_ok=True)

    candidates = [s for s in scored_items if s.grade in ("S", "A")]
    written_files: list[str] = []

    for sc in candidates:
        if len(written_files) >= max_notes:
            break
        topic = classify_topic(sc)
        fname = f"{slugify(sc.item.title)}.md"
        note_path = notes_dir / fname
        if note_path.exists():
            continue

        body = llm_router.distill_wiki_note(sc) if llm_router else None
        if body:
            frontmatter = (
                f"---\n"
                f"title: \"{sc.item.title.replace('\"', '')}\"\n"
                f"date: {date_str}\n"
                f"grade: {sc.grade}\n"
                f"topic: {topic}\n"
                f"source: {sc.item.source}\n"
                f"url: {sc.item.url}\n"
                f"compiled_by: llm\n"
                f"---\n\n"
            )
            content = frontmatter + body + "\n"
        else:
            content = _render_rule_note(sc, topic, date_str)

        note_path.write_text(content, encoding="utf-8")
        rel_note = f"notes/{date_str}/{fname}"
        written_files.append(rel_note)
        _append_to_topic_page(topics_dir / f"{topic}.md", topic, date_str, sc, rel_note)

    _rebuild_wiki_index(wiki_dir)
    return {"written": len(written_files), "files": written_files}


def _append_to_topic_page(topic_path: Path, topic: str, date_str: str, sc: ScoredItem, rel_note: str) -> None:
    """向主题维基页增量追加新条目（幂等防重）。"""
    if not topic_path.exists():
        header = (
            f"# 主题 Wiki：{topic}\n\n"
            f"> 由 OmniRadar LLM Wiki 引擎自动增量编译维护。返回 [[index|知识库总索引]]。\n\n"
            f"## 知识演进时间线\n\n"
        )
        topic_path.write_text(header, encoding="utf-8")

    existing = topic_path.read_text(encoding="utf-8")
    if sc.item.url in existing or rel_note in existing:
        return

    entry = (
        f"- **[{date_str}] `[{sc.grade}]` {sc.item.title}**（{sc.item.source}）\n"
        f"  - 摘要：{sc.digest or sc.item.summary[:90]}\n"
        f"  - 卡片：[查看方法论卡片](../{rel_note}) ｜ [原文链接]({sc.item.url})\n"
    )
    topic_path.write_text(existing + entry, encoding="utf-8")


def _rebuild_wiki_index(wiki_dir: Path) -> None:
    """重建人机共读的知识库总目录 wiki/index.md。"""
    topics_dir = wiki_dir / "topics"
    notes_root = wiki_dir / "notes"

    topic_files = sorted(topics_dir.glob("*.md")) if topics_dir.exists() else []
    note_files = sorted(notes_root.rglob("*.md"), reverse=True) if notes_root.exists() else []

    lines = [
        "# OmniRadar LLM Wiki 知识库总索引",
        "",
        "> 采用 **RAG（查明细） + LLM Wiki（读编译百科）** 双轨架构：每日自动将 S/A 级高价值情报编译沉淀至此，可直接用 Obsidian 打开或通过 `python -m omni_radar.cli ask \"你的问题\"` 检索问答。",
        "",
        f"- **主题页数量**：{len(topic_files)}",
        f"- **已沉淀方法论卡片**：{len(note_files)}",
        "",
        "## 主题维基导航",
        "",
    ]
    for tf in topic_files:
        cnt = tf.read_text(encoding="utf-8").count("- **[")
        lines.append(f"- [{tf.stem}](topics/{tf.name})（已沉淀 {cnt} 条）")

    lines.extend(["", "## 最近沉淀卡片（Top 20）", ""])
    for nf in note_files[:20]:
        rel = nf.relative_to(wiki_dir).as_posix()
        first_h1 = next(
            (ln[2:].strip() for ln in nf.read_text(encoding="utf-8").splitlines() if ln.startswith("# ")),
            nf.stem,
        )
        lines.append(f"- `{nf.parent.name}` · [{first_h1}]({rel})")

    (wiki_dir / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _tokenize_bm25(text: str) -> list[str]:
    """兼顾中文单字+双字及英文词的轻量化检索分词。"""
    low = (text or "").lower()
    raw_tokens = _TOKEN_RE.findall(low)
    out = list(raw_tokens)
    # 为连续中文补充 bi-gram 提升短语匹配精度
    zh_chars = [t for t in raw_tokens if len(t) == 1 and "\u4e00" <= t <= "\u9fff"]
    for i in range(len(zh_chars) - 1):
        out.append(zh_chars[i] + zh_chars[i + 1])
    return out


def search_wiki_bm25(wiki_dir: Path, query: str, top_k: int = 5) -> list[dict[str, Any]]:
    """对本地 Wiki 卡片执行 BM25 检索，返回带分值与路径溯源的 Top-K 结果。"""
    notes_root = wiki_dir / "notes"
    if not notes_root.exists():
        return []

    docs: list[dict[str, Any]] = []
    for p in sorted(notes_root.rglob("*.md")):
        text = p.read_text(encoding="utf-8", errors="ignore")
        tokens = _tokenize_bm25(text)
        if not tokens:
            continue
        title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), p.stem)
        url_m = re.search(r"^url:\s*(.+)$", text, re.M)
        docs.append({
            "path": p.relative_to(wiki_dir).as_posix(),
            "title": title,
            "url": url_m.group(1).strip() if url_m else "",
            "text": text,
            "tokens": tokens,
            "tf": Counter(tokens),
            "len": len(tokens),
        })

    if not docs:
        return []

    q_tokens = _tokenize_bm25(query)
    if not q_tokens:
        return []

    n_docs = len(docs)
    avg_len = sum(d["len"] for d in docs) / n_docs
    df: Counter[str] = Counter()
    for d in docs:
        for t in set(d["tokens"]):
            df[t] += 1

    k1, b = 1.5, 0.75
    scored: list[tuple[float, dict[str, Any]]] = []
    for d in docs:
        score = 0.0
        for qt in set(q_tokens):
            if qt not in d["tf"]:
                continue
            idf = math.log((n_docs - df[qt] + 0.5) / (df[qt] + 0.5) + 1.0)
            freq = d["tf"][qt]
            denom = freq + k1 * (1.0 - b + b * d["len"] / avg_len)
            score += idf * (freq * (k1 + 1.0)) / denom
        if score > 0:
            scored.append((round(score, 4), d))

    scored.sort(key=lambda x: x[0], reverse=True)
    results = []
    for s, d in scored[:top_k]:
        snippet = re.sub(r"^---.*?---\s*", "", d["text"], flags=re.S).strip()[:260]
        results.append({
            "score": s,
            "title": d["title"],
            "path": d["path"],
            "url": d["url"],
            "snippet": snippet,
        })
    return results
