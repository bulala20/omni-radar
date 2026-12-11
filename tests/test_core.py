"""OmniRadar V4.5 核心回归测试套件（纯标准库 unittest，零依赖一键执行）。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from omni_radar.collectors import RawItem, decode_tolerant, parse_rss_xml
from omni_radar.config import LLMConfig, NotifyConfig, StorageConfig
from omni_radar.dedup import canonicalize_url, deduplicate
from omni_radar.llm_router import LLMRouter, extract_json_payload
from omni_radar.notifier import build_feishu_card, dispatch_notifications
from omni_radar.ranking import score_and_fuse
from omni_radar.storage import RadarRepository
from omni_radar.wiki_engine import compile_wiki, search_wiki_bm25


class TestOmniRadarCore(unittest.TestCase):
    def test_tolerant_gbk_and_broken_xml_rss(self):
        # 模拟国内站 GB18030 编码 + 未闭合标签残缺 XML
        broken = (
            "<rss><channel><item><title><![CDATA[AI 智能体实战 & 变现复盘]]></title>"
            "<link>https://example.com/a?utm_source=test</link>"
            "<description>手把手拆解工作流架构</description>"
            "<pubDate>Fri, 11 Dec 2026 08:00:00 +0800</pubDate></item><unclosed>"
        ).encode("gb18030")
        decoded = decode_tolerant(broken)
        items = parse_rss_xml(decoded, source_name="测试中文源")
        self.assertEqual(len(items), 1)
        self.assertIn("AI 智能体实战", items[0].title)

    def test_three_layer_dedup_url_and_simhash(self):
        self.assertEqual(
            canonicalize_url("https://example.com/post/1/?utm_source=x&id=9"),
            "https://example.com/post/1?id=9",
        )
        items = [
            RawItem("源A", "1", "OpenAI 发布全新企业级 AI Agent 工作流编排框架引发开发者热议", "https://a.com/1?utm_source=rss", "详细架构拆解", metrics={"points": 100}),
            # 同 URL 不同追踪参数 -> Layer 1 拦截
            RawItem("源B", "2", "完全不同标题但同链接", "https://a.com/1?utm_medium=social", "重复链接"),
            # 相近中文标题 -> Layer 3 SimHash 拦截
            RawItem("源C", "3", "OpenAI 发布全新企业级 AI Agent 工作流编排框架引发社区开发者热议", "https://c.com/3", "详细架构拆解"),
            # 完全独立事件 -> 保留
            RawItem("源D", "4", "MySQL 9.0 索引优化与 Docker 容器化部署实践指南", "https://d.com/4", "数据库性能调优"),
        ]
        rep = deduplicate(items, max_hamming=8)
        self.assertEqual(len(rep.unique_items), 2)
        self.assertEqual(rep.dropped_url, 1)
        self.assertEqual(rep.dropped_simhash, 1)

    def test_rrf_cross_validation_and_llm_graceful_fallback(self):
        items = [
            RawItem("HN", "1", "LLM Wiki 开源实战工作流", "https://cooltool.dev/blog", "含完整 SOP 与开源代码", metrics={"points": 220}),
            RawItem("掘金", "2", "深度评测 cooltool.dev 的 RAG 架构", "https://juejin.cn/post/1", "参考 https://cooltool.dev/docs 实操复盘", metrics={"likes": 60}),
            RawItem("快讯", "3", "今日盘中股价小幅波动快讯", "https://news.example.com/3", "常规早报收盘"),
        ]
        seen_map = {(it.source, it.external_id): (True, 2 if it.external_id == "1" else 1) for it in items}
        scored, validated = score_and_fuse(items, seen_map)
        self.assertTrue(any(v["domain"] == "cooltool.dev" for v in validated))
        self.assertEqual(scored[0].item.external_id, "1")

        # 无 Key 时必须平滑降级至 rule_fallback 且不抛异常
        router = LLMRouter(LLMConfig(api_key=""))
        ok = router.grade_batch(scored)
        self.assertFalse(ok)
        self.assertEqual(router.mode, "rule_fallback")
        self.assertIn(scored[0].grade, ("S", "A"))

        # JSON 容错提取测试
        parsed = extract_json_payload('```json\n[{"grade":"S","channel":"ai"}]\n```')
        self.assertEqual(parsed[0]["grade"], "S")

    def test_sqlite_idempotency_incremental_push_and_llm_wiki_bm25(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = RadarRepository(StorageConfig(sqlite_path=tmp_path / "test.db"))
            try:
                it = RawItem("HN", "hn:99", "基于 Karpathy LLM Wiki 搭建企业知识库实战", "https://example.com/wiki", "包含 RAG 与 Wiki 混合检索架构与 SOP")
                is_new1, cnt1 = repo.upsert_raw(it, "2026-12-11")
                is_new2, cnt2 = repo.upsert_raw(it, "2026-12-11")
                self.assertTrue(is_new1)
                self.assertFalse(is_new2)
                self.assertEqual((cnt1, cnt2), (1, 2))

                scored, _ = score_and_fuse([it], {(it.source, it.external_id): (False, 2)})
                scored[0].grade = "S"
                repo.update_evaluation(it.source, it.external_id, "ai", "S", "高价值", "Wiki架构", 9.0, 0.015)
                repo.commit()

                # 增量推送查询与标记幂等
                unpushed = repo.fetch_unpushed_high_value(("S", "A"), limit=5)
                self.assertEqual(len(unpushed), 1)
                card = build_feishu_card("2026-12-11", unpushed, {"raw_count": 1, "unique_count": 1})
                self.assertEqual(card["msg_type"], "interactive")
                dry_res = dispatch_notifications(NotifyConfig(dry_run=True), "2026-12-11", unpushed, {})
                self.assertTrue(dry_res["dry_run"])
                repo.mark_pushed([unpushed[0]["id"]])
                repo.commit()
                self.assertEqual(len(repo.fetch_unpushed_high_value(("S", "A"), limit=5)), 0)

                # LLM Wiki 编译 + BM25 检索
                wiki_dir = tmp_path / "wiki"
                wres = compile_wiki(wiki_dir, scored, "2026-12-11", llm_router=None, max_notes=5)
                self.assertEqual(wres["written"], 1)
                self.assertTrue((wiki_dir / "index.md").exists())
                hits = search_wiki_bm25(wiki_dir, "LLM Wiki 企业知识库", top_k=3)
                self.assertEqual(len(hits), 1)
                self.assertIn("LLM Wiki", hits[0]["title"])
            finally:
                repo.close()


if __name__ == "__main__":
    unittest.main()
