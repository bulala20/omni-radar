"""现代化响应式静态 HTML 仪表盘渲染器（继承 intl-digests / ai-radar 视觉优势并升级 V4.5）。

特点：
- 一眼看清 S/A/B/C 四级价值标、跨源验证徽章、社区信号标签、LLM 评级理由；
- 顶部内嵌“运行健康心跳 + 去重拦截率 + 预估单日成本”企业级观测条；
- 支持前端纯 JS 按评级（全部 / S / A）与关键词实时筛选，无需后端服务，完美托管 GitHub Pages / Cloudflare Pages。
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .ranking import ScoredItem

CHANNEL_META = {
    "ai": {"zh": "AI 工程与 Agent 前沿", "en": "AI & Agent Engineering", "color": "#2563eb"},
    "media": {"zh": "内容运营、直播与增长", "en": "Operations & Growth", "color": "#d97706"},
    "industry": {"zh": "行业动态与商业洞察", "en": "Industry & Business", "color": "#059669"},
}

GRADE_META = {
    "S": ("#dc2626", "可复用实操"),
    "A": ("#ea580c", "高价值洞见"),
    "B": ("#2563eb", "常规资讯"),
    "C": ("#64748b", "低密度快讯"),
}


def _esc(s: Any) -> str:
    return html.escape(str(s or ""), quote=True)


def render_dashboard_html(
    date_str: str,
    date_label: str,
    scored_items: list[ScoredItem],
    validated_domains: list[dict[str, Any]],
    run_summary: dict[str, Any],
    archive_dates: list[str],
) -> str:
    channels: dict[str, list[ScoredItem]] = {"ai": [], "media": [], "industry": []}
    order = {"S": 0, "A": 1, "B": 2, "C": 3}
    for sc in scored_items:
        channels.setdefault(sc.channel, []).append(sc)
    for cid in channels:
        channels[cid].sort(key=lambda x: (order.get(x.grade, 4), -x.rrf_score))
        channels[cid] = channels[cid][:30]

    total = sum(len(v) for v in channels.values())
    sa_cnt = sum(1 for v in channels.values() for x in v if x.grade in ("S", "A"))

    sec_blocks = []
    nav_parts = []
    for cid, meta in CHANNEL_META.items():
        items = channels.get(cid, [])
        nav_parts.append(
            f'<a class="nav-pill" href="#{cid}" style="--accent:{meta["color"]}">'
            f'{_esc(meta["zh"])} <span class="cnt">{len(items)}</span></a>'
        )
        cards = []
        for sc in items:
            gcolor, glabel = GRADE_META.get(sc.grade, GRADE_META["B"])
            sig_html = "".join(f'<span class="sig">{_esc(s)}</span>' for s in sc.signals[:3])
            reason_html = f'<div class="reason">💡 {_esc(sc.reason)}</div>' if sc.reason else ""
            cards.append(f"""
      <article class="card" data-grade="{_esc(sc.grade)}" data-text="{_esc((sc.item.title + ' ' + sc.digest + ' ' + sc.item.source).lower())}" style="--accent:{gcolor}">
        <div class="card-top">
          <span class="badge" style="background:{gcolor}">{_esc(sc.grade)} · {_esc(glabel)}</span>
          <span class="pub">{_esc(sc.item.pub_label or date_str)}</span>
        </div>
        <h3 class="title"><a href="{_esc(sc.item.url)}" target="_blank" rel="noopener noreferrer">{_esc(sc.item.title)}</a></h3>
        <p class="digest">{_esc(sc.digest or sc.item.summary[:100])}</p>
        {reason_html}
        <div class="signals">{sig_html}</div>
        <div class="card-foot">
          <span class="src">{_esc(sc.item.source)}</span>
          <span class="rrf">RRF {sc.rrf_score:.4f}</span>
          <a class="go" href="{_esc(sc.item.url)}" target="_blank" rel="noopener noreferrer">原文 ↗</a>
        </div>
      </article>""")
        sec_blocks.append(f"""
  <section id="{cid}" class="section">
    <div class="sec-head" style="--accent:{meta['color']}">
      <span class="bar"></span>
      <h2>{_esc(meta['zh'])} <small>{_esc(meta['en'])}</small></h2>
      <span class="sec-cnt">{len(items)} 条</span>
    </div>
    <div class="grid">{''.join(cards) or '<p class="empty">本频道今日暂无达标条目</p>'}</div>
  </section>""")

    cross_html = ""
    if validated_domains:
        chips = "".join(
            f'<span class="xchip">🔥 {_esc(v["domain"])}（跨 {len(v["sources"])} 源 / {v["items"]} 条）</span>'
            for v in validated_domains[:8]
        )
        cross_html = f'<div class="cross-box"><b>跨源交叉验证热点：</b>{chips}</div>'

    archive_html = " · ".join(
        f'<a href="archive/{_esc(d)}.html">{_esc(d)}</a>' for d in archive_dates[:14]
    ) or "今日首次归档"

    dedup_rate = round(
        run_summary.get("dropped_dup", 0) / max(1, run_summary.get("raw_count", 1)) * 100.0, 1
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>OmniRadar V4.5 · 每日多源情报与 LLM Wiki 看板</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
:root{{--bg:#0b1120;--panel:#111827;--card:#172033;--line:#263248;--ink:#f1f5f9;--muted:#94a3b8;--soft:#1e293b}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--ink);line-height:1.6}}
a{{color:inherit;text-decoration:none}}
.hero{{background:linear-gradient(135deg,#0f172a 0%,#1e3a8a 52%,#312e81 100%);padding:42px 20px 32px;border-bottom:1px solid var(--line)}}
.inner{{max-width:1240px;margin:0 auto}}
.tag{{display:inline-block;font-size:12px;letter-spacing:1.6px;background:rgba(255,255,255,.14);padding:4px 12px;border-radius:20px;margin-bottom:12px}}
.hero h1{{font-size:30px;font-weight:800;margin-bottom:8px}}
.hero p{{color:#cbd5e1;font-size:14.5px;margin-bottom:18px}}
.kpi-row{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}}
.kpi{{background:rgba(15,23,42,.55);border:1px solid rgba(255,255,255,.14);border-radius:12px;padding:12px 14px}}
.kpi b{{display:block;font-size:20px;color:#fff}}
.kpi span{{font-size:12px;color:#94a3b8}}
.toolbar{{position:sticky;top:0;z-index:40;background:rgba(11,17,32,.92);backdrop-filter:blur(10px);border-bottom:1px solid var(--line);padding:12px 20px}}
.toolbar-in{{max-width:1240px;margin:0 auto;display:flex;flex-wrap:wrap;gap:8px;align-items:center}}
.nav-pill{{padding:6px 12px;border-radius:18px;background:var(--soft);font-size:13px;border:1px solid var(--line);transition:.15s}}
.nav-pill:hover{{border-color:var(--accent);color:#fff}}
.cnt{{background:rgba(255,255,255,.1);padding:1px 7px;border-radius:10px;font-size:11px;margin-left:4px}}
.filters{{margin-left:auto;display:flex;gap:6px;align-items:center;flex-wrap:wrap}}
.fbtn{{background:var(--soft);color:var(--ink);border:1px solid var(--line);padding:5px 11px;border-radius:14px;font-size:12px;cursor:pointer}}
.fbtn.active{{background:#2563eb;border-color:#3b82f6;color:#fff}}
#q{{background:var(--panel);border:1px solid var(--line);color:var(--ink);padding:6px 12px;border-radius:14px;font-size:12.5px;width:190px}}
.wrap{{max-width:1240px;margin:0 auto;padding:24px 20px 56px}}
.cross-box{{background:rgba(234,88,12,.12);border:1px solid rgba(234,88,12,.35);border-radius:12px;padding:12px 16px;margin-bottom:24px;font-size:13px;display:flex;flex-wrap:wrap;gap:8px;align-items:center}}
.xchip{{background:rgba(234,88,12,.22);padding:3px 10px;border-radius:12px;font-size:12px;color:#fed7aa}}
.section{{margin-bottom:40px;scroll-margin-top:76px}}
.sec-head{{display:flex;align-items:center;gap:10px;margin-bottom:16px}}
.bar{{width:5px;height:22px;background:var(--accent);border-radius:3px}}
.sec-head h2{{font-size:20px;font-weight:700}}
.sec-head small{{font-size:12.5px;color:var(--muted);font-weight:400;margin-left:6px}}
.sec-cnt{{margin-left:auto;font-size:12px;color:#93c5fd;background:var(--soft);padding:3px 10px;border-radius:12px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:14px}}
.card{{background:var(--card);border:1px solid var(--line);border-top:3px solid var(--accent);border-radius:12px;padding:16px;display:flex;flex-direction:column;gap:9px;transition:.18s}}
.card:hover{{transform:translateY(-2px);border-color:#475569;box-shadow:0 10px 26px rgba(0,0,0,.35)}}
.card.hidden{{display:none}}
.card-top{{display:flex;align-items:center;justify-content:space-between;gap:8px}}
.badge{{font-size:11.5px;font-weight:700;color:#fff;padding:2px 9px;border-radius:10px}}
.pub{{font-size:11.5px;color:var(--muted)}}
.title{{font-size:15px;font-weight:700;line-height:1.45}}
.title a:hover{{color:#60a5fa}}
.digest{{font-size:13px;color:#cbd5e1;flex:1}}
.reason{{font-size:12px;color:#fde68a;background:rgba(245,158,11,.12);border-radius:8px;padding:6px 9px}}
.signals{{display:flex;flex-wrap:wrap;gap:5px}}
.sig{{font-size:11px;color:#93c5fd;background:rgba(37,99,235,.16);padding:2px 8px;border-radius:8px}}
.card-foot{{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted);padding-top:6px;border-top:1px solid rgba(255,255,255,.06)}}
.src{{background:var(--soft);padding:2px 8px;border-radius:8px;max-width:52%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.rrf{{font-family:monospace;font-size:11px;opacity:.75}}
.go{{margin-left:auto;color:#60a5fa;font-weight:600}}
.empty{{color:var(--muted);font-size:13px}}
.foot{{max-width:1240px;margin:0 auto;padding:22px 20px 44px;border-top:1px solid var(--line);color:var(--muted);font-size:12.5px}}
.foot a{{color:#60a5fa}}
</style>
</head>
<body>
<header class="hero">
  <div class="inner">
    <span class="tag">OMNIRADAR V4.5 · MULTI-SOURCE + SIMHASH + RRF + LLM WIKI</span>
    <h1>📡 每日多源行业情报与知识沉淀看板</h1>
    <p>并发多源采集 → SimHash 语义去重 → RRF 热度融合 → 分层大模型评级与优雅降级 → LLM Wiki 增量编译 & 飞书群增量推送</p>
    <div class="kpi-row">
      <div class="kpi"><b>{_esc(date_label)}</b><span>北京时间更新</span></div>
      <div class="kpi"><b>{run_summary.get('raw_count', 0)} → {total}</b><span>原始采集 → 精选展示（去重率 {dedup_rate}%）</span></div>
      <div class="kpi"><b>{sa_cnt} 条</b><span>S/A 高价值信号（已编译 Wiki {run_summary.get('wiki_written', 0)} 篇）</span></div>
      <div class="kpi"><b>{run_summary.get('elapsed_sec', 0)}s / ¥{run_summary.get('estimated_cost_cny', 0.0):.4f}</b><span>运行耗时 / 预估 Token 成本（{_esc(run_summary.get('llm_mode', ''))}）</span></div>
    </div>
  </div>
</header>

<nav class="toolbar">
  <div class="toolbar-in">
    {''.join(nav_parts)}
    <div class="filters">
      <button class="fbtn active" data-f="ALL">全部</button>
      <button class="fbtn" data-f="S">仅 S 级</button>
      <button class="fbtn" data-f="SA">S + A 级</button>
      <input id="q" type="search" placeholder="筛选关键词 / 来源..." />
    </div>
  </div>
</nav>

<main class="wrap">
  {cross_html}
  {''.join(sec_blocks)}
</main>

<footer class="foot">
  <p>历史归档：{archive_html}</p>
  <p style="margin-top:8px">OmniRadar V4.5 · 存储引擎：{_esc(run_summary.get('storage_backend', 'sqlite'))} · 异常源数：{run_summary.get('error_count', 0)} · <a href="data/latest.json">查看 JSON 数据</a></p>
</footer>

<script>
(function(){{
  var curFilter = "ALL";
  var q = document.getElementById("q");
  var cards = document.querySelectorAll(".card");
  function apply(){{
    var kw = (q.value || "").trim().toLowerCase();
    cards.forEach(function(c){{
      var g = c.dataset.grade;
      var txt = c.dataset.text || "";
      var okG = curFilter === "ALL" || (curFilter === "S" && g === "S") || (curFilter === "SA" && (g === "S" || g === "A"));
      var okQ = !kw || txt.indexOf(kw) !== -1;
      c.classList.toggle("hidden", !(okG && okQ));
    }});
  }}
  document.querySelectorAll(".fbtn").forEach(function(b){{
    b.addEventListener("click", function(){{
      document.querySelectorAll(".fbtn").forEach(function(x){{ x.classList.remove("active"); }});
      b.classList.add("active");
      curFilter = b.dataset.f;
      apply();
    }});
  }});
  q.addEventListener("input", apply);
}})();
</script>
</body>
</html>"""


def save_dashboard_bundle(
    site_dir: Path,
    date_str: str,
    date_label: str,
    scored_items: list[ScoredItem],
    validated_domains: list[dict[str, Any]],
    run_summary: dict[str, Any],
) -> Path:
    """保存当日首页 site/index.html、按日快照 site/archive/YYYY-MM-DD.html 与 site/data/latest.json。"""
    archive_dir = site_dir / "archive"
    data_dir = site_dir / "data"
    archive_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    existing_dates = sorted({p.stem for p in archive_dir.glob("*.html")} | {date_str}, reverse=True)
    html_str = render_dashboard_html(
        date_str=date_str,
        date_label=date_label,
        scored_items=scored_items,
        validated_domains=validated_domains,
        run_summary=run_summary,
        archive_dates=existing_dates,
    )

    index_path = site_dir / "index.html"
    arch_path = archive_dir / f"{date_str}.html"
    index_path.write_text(html_str, encoding="utf-8")
    arch_path.write_text(html_str, encoding="utf-8")

    payload = {
        "date": date_str,
        "summary": run_summary,
        "cross_validated": validated_domains,
        "items": [
            {
                "title": s.item.title,
                "url": s.item.url,
                "source": s.item.source,
                "channel": s.channel,
                "grade": s.grade,
                "reason": s.reason,
                "digest": s.digest,
                "pre_score": s.pre_score,
                "rrf_score": s.rrf_score,
                "seen_count": s.seen_count,
                "signals": s.signals,
                "published": s.item.published,
            }
            for s in scored_items[:60]
        ],
    }
    (data_dir / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return index_path
