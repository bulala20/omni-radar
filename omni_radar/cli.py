"""OmniRadar V4.5 统一命令行入口。

用法示例：
  python -m omni_radar.cli run                   # 运行完整采集/评级/Wiki/报表/看板流水线
  python -m omni_radar.cli run --dry-run-notify  # 试运行推送并预览飞书卡片
  python -m omni_radar.cli ask "RAG 和 LLM Wiki" # 对本地 LLM Wiki 知识库执行 BM25 检索问答
  python -m omni_radar.cli report                # 基于历史库重新生成 Pandas 趋势报表
  python -m omni_radar.cli health                # 查看近 30 次运行 72h 稳态与累计 Token 成本账单
"""
from __future__ import annotations

import argparse
import json
import sys

from .analytics import generate_analytics
from .collectors import today_str
from .config import load_config
from .pipeline import run_pipeline
from .storage import RadarRepository
from .wiki_engine import search_wiki_bm25


def _ensure_utf8_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    res = run_pipeline(cfg, notify_override_dry_run=args.dry_run_notify)
    if args.json:
        print(json.dumps(res["run_summary"], ensure_ascii=False, indent=2))
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    hits = search_wiki_bm25(cfg.wiki_dir, args.query, top_k=args.top_k)
    if not hits:
        print(f"未在本地 LLM Wiki（{cfg.wiki_dir}）中检索到与「{args.query}」匹配的卡片，请先运行 `python -m omni_radar.cli run`。")
        return 0
    print(f"=== 本地 LLM Wiki BM25 检索结果（Query: {args.query}）===\n")
    for idx, h in enumerate(hits, 1):
        print(f"{idx}. [{h['score']}] {h['title']}")
        print(f"   卡片路径: wiki/{h['path']}")
        if h["url"]:
            print(f"   原文溯源: {h['url']}")
        print(f"   片段预览: {h['snippet'].replace(chr(10), ' ')[:160]}...\n")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    repo = RadarRepository(cfg.storage)
    try:
        summary = generate_analytics(
            items=repo.query_recent_items(limit=1000),
            runs=repo.query_recent_runs(limit=30),
            out_dir=cfg.data_dir / "reports",
            date_str=today_str(),
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        repo.close()
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    repo = RadarRepository(cfg.storage)
    try:
        runs = repo.query_recent_runs(limit=15)
        if not runs:
            print("尚无运行记录，请先执行 `python -m omni_radar.cli run`。")
            return 0
        ok_cnt = sum(1 for r in runs if r.get("status") == "ok")
        total_cost = sum(float(r.get("estimated_cost_cny") or 0.0) for r in runs)
        print(f"=== OmniRadar 健康审计（存储: {repo.backend} | 近 {len(runs)} 次成功率: {ok_cnt}/{len(runs)} | 累计成本: ¥{total_cost:.5f}）===")
        for r in runs:
            print(
                f"  [{r['run_at']}] status={r['status']} raw={r['raw_count']} unique={r['unique_count']} "
                f"new={r['new_count']} S/A={r['sa_count']} wiki={r['wiki_written']} "
                f"push={r['pushed_count']} err={r['error_count']} mode={r['llm_mode']} "
                f"cost=¥{float(r['estimated_cost_cny']):.4f} elapsed={r['elapsed_sec']}s"
            )
    finally:
        repo.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    parser = argparse.ArgumentParser(prog="omni-radar", description="OmniRadar V4.5 多源情报雷达与 LLM Wiki 引擎")
    parser.add_argument("-c", "--config", default=None, help="自定义 config.json 路径")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="运行完整每日采集、去重、评级、Wiki 编译、推送与看板生成")
    p_run.add_argument("--dry-run-notify", action="store_true", help="仅预览推送卡片，不实际发往群机器人")
    p_run.add_argument("--json", action="store_true", help="末尾以 JSON 格式打印运行摘要")
    p_run.set_defaults(func=cmd_run)

    p_ask = sub.add_parser("ask", help="对本地 LLM Wiki 知识库执行 BM25 检索问答")
    p_ask.add_argument("query", help="检索问题或关键词")
    p_ask.add_argument("-k", "--top-k", type=int, default=5, help="返回条数（默认 5）")
    p_ask.set_defaults(func=cmd_ask)

    p_rep = sub.add_parser("report", help="重新生成历史趋势分析报表")
    p_rep.set_defaults(func=cmd_report)

    p_hl = sub.add_parser("health", help="查看近期运行健康心跳与 Token 成本账单")
    p_hl.set_defaults(func=cmd_health)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
