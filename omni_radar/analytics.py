"""数据分析与趋势报表引擎（优先使用 Pandas，缺包时自动回退至标准库，保证任何环境零崩溃）。

输出：
1. 各信源有效率统计（S/A 级高价值占比，帮助团队淘汰灌水信源）；
2. 评级分布与频道分布；
3. 近期高频趋势词 Top 15；
4. 最近运行 72 小时稳态成功率与累计 Token 成本账单。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "into", "about", "what",
    "how", "are", "was", "new", "using", "via", "http", "https", "com", "www",
    "一个", "我们", "什么", "如何", "可以", "这个", "已经", "通过", "支持", "实现", "基于", "最新",
}
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9.+-]{2,}|[\u4e00-\u9fff]{2,4}")


def _extract_top_keywords(titles: list[str], top_n: int = 15) -> list[tuple[str, int]]:
    counter: Counter[str] = Counter()
    for t in titles:
        for w in _WORD_RE.findall(t or ""):
            wl = w.lower()
            if wl in _STOPWORDS or wl.isdigit():
                continue
            counter[w] += 1
    return counter.most_common(top_n)


def generate_analytics(
    items: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    out_dir: Path,
    date_str: str,
) -> dict[str, Any]:
    """生成 Markdown 趋势报表与 JSON 统计摘要。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    engine = "stdlib"
    source_rows: list[dict[str, Any]] = []
    grade_dist: dict[str, int] = {}

    try:
        import pandas as pd  # noqa: PLC0415

        if items:
            df = pd.DataFrame(items)
            engine = "pandas"
            grade_dist = {str(k): int(v) for k, v in df["grade"].value_counts().to_dict().items()}
            df["is_sa"] = df["grade"].isin(["S", "A"])
            grp = (
                df.groupby("source")
                .agg(total=("id", "count"), sa_cnt=("is_sa", "sum"), avg_score=("pre_score", "mean"))
                .reset_index()
            )
            grp["sa_rate"] = (grp["sa_cnt"] / grp["total"] * 100.0).round(1)
            grp = grp.sort_values(by=["sa_cnt", "total"], ascending=False)
            for row in grp.to_dict(orient="records"):
                source_rows.append({
                    "source": row["source"],
                    "total": int(row["total"]),
                    "sa_cnt": int(row["sa_cnt"]),
                    "sa_rate": float(row["sa_rate"]),
                    "avg_score": round(float(row["avg_score"]), 2),
                })
    except ImportError:
        # 优雅回退：纯 Python 标准库统计
        by_src: dict[str, list[dict[str, Any]]] = {}
        g_cnt: Counter[str] = Counter()
        for it in items:
            g = str(it.get("grade", "B"))
            g_cnt[g] += 1
            by_src.setdefault(str(it.get("source", "unknown")), []).append(it)
        grade_dist = dict(g_cnt)
        for src, rows in by_src.items():
            sa = sum(1 for r in rows if r.get("grade") in ("S", "A"))
            avg_s = sum(float(r.get("pre_score") or 0) for r in rows) / max(1, len(rows))
            source_rows.append({
                "source": src,
                "total": len(rows),
                "sa_cnt": sa,
                "sa_rate": round(sa / max(1, len(rows)) * 100.0, 1),
                "avg_score": round(avg_s, 2),
            })
        source_rows.sort(key=lambda x: (-x["sa_cnt"], -x["total"]))

    top_kws = _extract_top_keywords([str(i.get("title", "")) for i in items], top_n=15)
    ok_runs = sum(1 for r in runs if r.get("status") == "ok")
    total_cost = round(sum(float(r.get("estimated_cost_cny") or 0.0) for r in runs), 5)
    total_tokens = sum(int(r.get("prompt_tokens") or 0) + int(r.get("completion_tokens") or 0) for r in runs)

    summary = {
        "date": date_str,
        "engine": engine,
        "total_items_in_db": len(items),
        "grade_distribution": grade_dist,
        "source_efficiency": source_rows,
        "top_keywords": [{"keyword": k, "count": c} for k, c in top_kws],
        "runs_checked": len(runs),
        "runs_ok": ok_runs,
        "stability_rate_pct": round(ok_runs / max(1, len(runs)) * 100.0, 1),
        "cumulative_tokens": total_tokens,
        "cumulative_cost_cny": total_cost,
    }

    md_lines = [
        f"# OmniRadar 数据洞察与运行稳态报表（{date_str}）",
        "",
        f"> 分析引擎：`{engine}` ｜ 历史入库总量：**{len(items)}** 条 ｜ 近期运行成功率：**{summary['stability_rate_pct']}%**（{ok_runs}/{len(runs)}）｜ 累计 Token：**{total_tokens}** ｜ 累计预估费用：**¥{total_cost:.5f}**",
        "",
        "## 一、评级分布",
        "",
        "｜".join(f"**{g}级**：{grade_dist.get(g, 0)} 条" for g in ("S", "A", "B", "C")),
        "",
        "## 二、各信源有效率排行（S/A 高价值占比）",
        "",
        "| 信源 | 入库总量 | S/A 数量 | 高价值占比 | 平均粗筛分 |",
        "|---|---:|---:|---:|---:|",
    ]
    for r in source_rows[:20]:
        md_lines.append(f"| {r['source']} | {r['total']} | {r['sa_cnt']} | {r['sa_rate']}% | {r['avg_score']} |")

    md_lines.extend(["", "## 三、高频趋势热词 Top 15", ""])
    md_lines.append(" · ".join(f"`{k}` ({c})" for k, c in top_kws) or "暂无数据")
    md_lines.append("")

    md_path = out_dir / f"analytics-{date_str}.md"
    latest_md = out_dir / "analytics-latest.md"
    json_path = out_dir / "analytics-latest.json"
    content = "\n".join(md_lines)
    md_path.write_text(content, encoding="utf-8")
    latest_md.write_text(content, encoding="utf-8")
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
