"""Scrapy 采集适配器示例：用于无官方 RSS/API 的行业动态页或竞品公告页。

将抓到的结构化页面字段映射为 OmniRadar 统一 JSONL 契约，可直接导入 SQLite/MySQL。
运行方式（需安装 scrapy）：
    scrapy runspider scrapy_adapter/game_news_spider.py -o data/scrapy_output.jsonl
"""
from __future__ import annotations

from datetime import datetime, timezone

try:
    import scrapy
except ImportError as exc:  # pragma: no cover
    raise SystemExit("运行 Scrapy 适配器前请先安装: pip install scrapy") from exc


class PublicTechBooksSpider(scrapy.Spider):
    """合规公开站点采集模板（可替换为目标行业资讯/公告列表页）。"""

    name = "omni_public_adapter"
    custom_settings = {
        "ROBOTSTXT_OBEY": True,
        "DOWNLOAD_DELAY": 1.0,
        "CONCURRENT_REQUESTS": 4,
        "RETRY_TIMES": 2,
        "FEED_EXPORT_ENCODING": "utf-8",
        "USER_AGENT": "OmniRadar-ScrapyAdapter/4.5 (+https://github.com/bulala20/omni-radar)",
    }
    start_urls = ["https://books.toscrape.com/catalogue/category/books_1/index.html"]
    max_pages = 2

    def parse(self, response, page: int = 1):
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for card in response.css("article.product_pod"):
            title = card.css("h3 a::attr(title)").get(default="").strip()
            rel_url = card.css("h3 a::attr(href)").get(default="").strip()
            price = card.css("p.price_color::text").get(default="").strip()
            abs_url = response.urljoin(rel_url)
            if title:
                yield {
                    "source": "scrapy:public_catalog",
                    "external_id": abs_url,
                    "title": title,
                    "url": abs_url,
                    "summary": f"公开采集示例条目 | 标价: {price}",
                    "published": now_iso,
                    "channel_hint": "industry",
                    "metrics": {},
                }

        next_page = response.css("li.next a::attr(href)").get()
        if next_page and page < self.max_pages:
            yield response.follow(next_page, callback=self.parse, cb_kwargs={"page": page + 1})
