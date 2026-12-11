"""OmniRadar V4.5 主流水线编排器。

完整执行链路：
collect（多源并发采集）
 -> dedup（URL + 标题 + 64位 SimHash 三层去重）
 -> store（SQLite / MySQL 幂等落库 + seen_count 追踪）
 -> rank（确定性粗筛 + RRF 融合 + 跨源域名交叉验证）
 -> llm_grade（分层多模型批量 S/A/B/C 评级 + 异常优雅降级 + 成本计量）
 -> wiki_compile（S/A 级高价值内容增量编译至 LLM Wiki）
 -> notify（飞书 / 企微 / 钉钉 增量零重复卡片推送）
 -> analytics（Pandas / 标准库趋势报表与信源有效率统计）
 -> dashboard（生成响应式静态 HTML 看板与每日快照）
"""
from __future__ import annotations

import json
import time
from typing import Any

from .analytics import generate_analytics
from .collectors import collect_all, now_beijing, today_str
from .config import AppConfig
from .dashboard import save_dashboard_bundle
from .dedup import deduplicate
from .llm_router import LLMRouter
from .notifier import dispatch_notifications
from .ranking import score_and_fuse
from .storage import RadarRepository
from .wiki_engine import compile_wiki


def run_pipeline(cfg: AppConfig, notify_override_dry_run: bool = False) -> dict[str, Any]:
    """运行完整 OmniRadar 流水线并返回可观测执行摘要。"""
    t0 = time.perf_counter()
    today = today_str()
    date_label = now_beijing().strftime("%Y-%m-%d %H:%M")

    if notify_override_dry_run:
        cfg.notify.dry_run = True

    # 1. 多源并发采集
    print("[1/8] 正在并发采集多源数据...")
    collected = collect_all(cfg)
    print(
        f"      采集完成: raw={len(collected.items)} 条, "
        f"源数={len(collected.source_stats)}, 异常={len(collected.errors)}, 耗时={collected.elapsed_sec}s"
    )

    # 2. 三层去重（URL + 标题归一 + SimHash）
    print("[2/8] 执行三层去重（URL / 标题 / SimHash）...")
    dedup_rep = deduplicate(collected.items, max_hamming=cfg.simhash_distance)
    print(
        f"      去重完成: unique={len(dedup_rep.unique_items)}, "
        f"拦截={dedup_rep.dropped_total} (url={dedup_rep.dropped_url}, "
        f"title={dedup_rep.dropped_title}, simhash={dedup_rep.dropped_simhash})"
    )

    # 3. 持久化幂等写入与 seen_count 追踪
    repo = RadarRepository(cfg.storage)
    try:
        print(f"[3/8] 幂等入库（存储后端: {repo.backend}）...")
        seen_map: dict[tuple[str, str], tuple[bool, int]] = {}
        new_count = 0
        for it in dedup_rep.unique_items:
            is_new, seen_cnt = repo.upsert_raw(it, today)
            seen_map[(it.source, it.external_id)] = (is_new, seen_cnt)
            if is_new:
                new_count += 1
        repo.commit()

        # 4. 确定性粗筛 + RRF 融合排序 + 跨源域名验证
        print("[4/8] 执行确定性粗筛、RRF 融合与跨源验证...")
        scored, validated_domains = score_and_fuse(dedup_rep.unique_items, seen_map)

        # 5. 两阶段省 Token 漏斗：仅对 Top-N 高潜候选执行分层 LLM 批量评级（带降级）
        print(f"[5/8] 执行 LLM 价值评级（Top {cfg.top_n_llm} 漏斗，无 Key 自动降级规则模式）...")
        router = LLMRouter(cfg.llm)
        router.grade_batch(scored[: cfg.top_n_llm])

        for sc in scored:
            repo.update_evaluation(
                source=sc.item.source,
                external_id=sc.item.external_id,
                channel=sc.channel,
                grade=sc.grade,
                reason=sc.reason,
                digest=sc.digest,
                pre_score=sc.pre_score,
                rrf_score=sc.rrf_score,
            )
        repo.commit()

        # 6. LLM Wiki 增量知识编译
        print("[6/8] 编译高价值信号至 LLM Wiki 知识库...")
        wiki_res = compile_wiki(
            wiki_dir=cfg.wiki_dir,
            scored_items=scored,
            date_str=today,
            llm_router=router if cfg.llm.available else None,
            max_notes=cfg.max_wiki_per_run,
        )

        # 导出待深拆队列（兼容 profit-radar Agent 二次深拆交接模式）
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        pending_path = cfg.data_dir / "pending_analysis.json"
        pending_payload = {
            "date": today,
            "candidates": [
                {
                    "title": s.item.title,
                    "url": s.item.url,
                    "source": s.item.source,
                    "grade": s.grade,
                    "rrf_score": s.rrf_score,
                    "seen_count": s.seen_count,
                    "signals": s.signals,
                    "digest": s.digest,
                }
                for s in scored[:20]
            ],
        }
        pending_path.write_text(json.dumps(pending_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        # 7. 飞书 / 企微 / 钉钉 增量零重复推送
        print("[7/8] 检查并执行增量零重复群推送...")
        sa_count = sum(1 for s in scored if s.grade in ("S", "A"))
        est_cost = router.usage.estimate_cny(cfg.llm.input_price_per_m, cfg.llm.output_price_per_m)
        elapsed = round(time.perf_counter() - t0, 2)

        run_summary = {
            "run_at": date_label,
            "raw_count": len(collected.items),
            "unique_count": len(dedup_rep.unique_items),
            "dropped_dup": dedup_rep.dropped_total,
            "new_count": new_count,
            "sa_count": sa_count,
            "wiki_written": wiki_res["written"],
            "pushed_count": 0,
            "error_count": len(collected.errors),
            "llm_mode": router.mode,
            "prompt_tokens": router.usage.prompt_tokens,
            "completion_tokens": router.usage.completion_tokens,
            "estimated_cost_cny": est_cost,
            "elapsed_sec": elapsed,
            "storage_backend": repo.backend,
            "status": "ok" if dedup_rep.unique_items else "degraded_empty",
        }

        target_grades = ("S",) if cfg.notify.min_grade == "S" else ("S", "A")
        unpushed = repo.fetch_unpushed_high_value(grades=target_grades, limit=cfg.notify.max_items_per_push)
        notify_res = dispatch_notifications(cfg.notify, today, unpushed, run_summary)
        if notify_res.get("sent", 0) > 0:
            repo.mark_pushed([int(x["id"]) for x in unpushed])
            run_summary["pushed_count"] = int(notify_res["sent"])

        run_summary["elapsed_sec"] = round(time.perf_counter() - t0, 2)
        repo.record_run(run_summary)
        repo.commit()

        # 8. 数据分析报表 + 静态仪表盘渲染
        print("[8/8] 生成 Pandas 趋势报表与响应式静态仪表盘...")
        analytics_summary = generate_analytics(
            items=repo.query_recent_items(limit=1000),
            runs=repo.query_recent_runs(limit=30),
            out_dir=cfg.data_dir / "reports",
            date_str=today,
        )
        index_path = save_dashboard_bundle(
            site_dir=cfg.site_dir,
            date_str=today,
            date_label=date_label,
            scored_items=scored,
            validated_domains=validated_domains,
            run_summary=run_summary,
        )

        print(
            f"[DONE] 看板: {index_path} | Wiki 新增: {wiki_res['written']} 篇 | "
            f"报表引擎: {analytics_summary['engine']} | 总耗时: {run_summary['elapsed_sec']}s"
        )
        return {
            "run_summary": run_summary,
            "source_stats": collected.source_stats,
            "errors": collected.errors,
            "wiki": wiki_res,
            "notify": notify_res,
            "analytics": analytics_summary,
            "dashboard_path": str(index_path),
        }
    finally:
        repo.close()
