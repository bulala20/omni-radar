"""多渠道增量零重复推送模块（借鉴 TrendRadar，支持飞书交互卡片 / 企业微信 / 钉钉）。

核心设计：
- 只推送数据库中尚未推送（pushed=0）的 S/A 级高价值情报，杜绝重复刷屏；
- 随卡片附带“今日健康心跳与 Token 成本账单”，方便业务与技术负责人一眼确认系统 72h 稳态；
- 支持 dry_run 模式，在本地无真实群 Webhook 时输出完整预览 JSON 便于测试与演示。
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any

from .config import NotifyConfig


def build_feishu_card(date_str: str, items: list[dict[str, Any]], run_summary: dict[str, Any]) -> dict[str, Any]:
    """构建飞书群聊交互卡片 Payload（msg_type=interactive）。"""
    elements: list[dict[str, Any]] = []
    for idx, it in enumerate(items, 1):
        badge = "🔴 S级" if it["grade"] == "S" else "🟠 A级"
        reason = f"\n> 评定：{it['reason']}" if it.get("reason") else ""
        elements.append({
            "tag": "markdown",
            "content": (
                f"**{idx}. [{badge}] [{it['title']}]({it['url']})**\n"
                f"{it.get('digest') or ''}{reason}\n"
                f"来源：`{it['source']}` ｜ 持续出现：`{it.get('seen_count', 1)}次`"
            ),
        })
        if idx < len(items):
            elements.append({"tag": "hr"})

    elements.append({
        "tag": "note",
        "elements": [{
            "tag": "plain_text",
            "content": (
                f"健康心跳：采集 {run_summary.get('raw_count', 0)} 条 → 去重后 {run_summary.get('unique_count', 0)} 条 "
                f"｜ 新增 {run_summary.get('new_count', 0)} 条 ｜ 报错 {run_summary.get('error_count', 0)} "
                f"｜ 模式：{run_summary.get('llm_mode', 'rule_fallback')} "
                f"｜ 预估成本：¥{run_summary.get('estimated_cost_cny', 0.0):.4f}"
            ),
        }],
    })

    return {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": f"📡 OmniRadar 每日高价值情报简报 · {date_str}"},
                "template": "blue",
            },
            "elements": elements,
        },
    }


def build_markdown_digest(date_str: str, items: list[dict[str, Any]], run_summary: dict[str, Any]) -> str:
    """构建企业微信 / 钉钉通用的 Markdown 简报正文。"""
    lines = [f"### 📡 OmniRadar 每日高价值情报 · {date_str}", ""]
    for idx, it in enumerate(items, 1):
        lines.append(f"{idx}. **[{it['grade']}级]** [{it['title']}]({it['url']})（{it['source']}）")
        if it.get("digest"):
            lines.append(f"   > {it['digest']}")
    lines.extend([
        "",
        f"---",
        f"心跳：采集 {run_summary.get('raw_count', 0)} → 唯一 {run_summary.get('unique_count', 0)} ｜ "
        f"耗时 {run_summary.get('elapsed_sec', 0)}s ｜ 预估成本 ¥{run_summary.get('estimated_cost_cny', 0.0):.4f}",
    ])
    return "\n".join(lines)


def _post_json(url: str, payload: dict[str, Any], timeout: int = 15) -> tuple[bool, str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "OmniRadar/4.5"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return 200 <= resp.status < 300, body[:200]
    except Exception as e:
        return False, str(e)


def dispatch_notifications(
    cfg: NotifyConfig,
    date_str: str,
    items: list[dict[str, Any]],
    run_summary: dict[str, Any],
) -> dict[str, Any]:
    """向已配置的群机器人渠道执行增量推送，返回发送回执。"""
    if not items:
        return {"sent": 0, "channels": [], "skipped": "no_new_high_value_items"}

    has_any_channel = bool(cfg.feishu_webhook or cfg.wecom_webhook or cfg.dingtalk_webhook)
    if cfg.dry_run or not has_any_channel:
        return {
            "sent": 0,
            "dry_run": True,
            "preview_count": len(items),
            "feishu_card_preview": build_feishu_card(date_str, items[:3], run_summary),
        }

    results: list[dict[str, Any]] = []
    any_ok = False
    if cfg.feishu_webhook:
        ok, msg = _post_json(cfg.feishu_webhook, build_feishu_card(date_str, items, run_summary))
        results.append({"channel": "feishu", "ok": ok, "detail": msg})
        any_ok = any_ok or ok

    md_text = build_markdown_digest(date_str, items, run_summary)
    if cfg.wecom_webhook:
        ok, msg = _post_json(cfg.wecom_webhook, {"msgtype": "markdown", "markdown": {"content": md_text}})
        results.append({"channel": "wecom", "ok": ok, "detail": msg})
        any_ok = any_ok or ok

    if cfg.dingtalk_webhook:
        ok, msg = _post_json(
            cfg.dingtalk_webhook,
            {"msgtype": "markdown", "markdown": {"title": f"OmniRadar 情报简报 {date_str}", "text": md_text}},
        )
        results.append({"channel": "dingtalk", "ok": ok, "detail": msg})
        any_ok = any_ok or ok

    return {"sent": len(items) if any_ok else 0, "channels": results}
