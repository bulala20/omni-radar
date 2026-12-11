"""多模型分层路由、边界化 Prompt、优雅降级与 Token 成本精确计量模块。

精准体现工程设计原则：
1. 按任务复杂度与成本分层路由：大批量评级走 fast_model，方法论深度蒸馏/Wiki 编译走 strong_model；
2. 边界化 Prompt：明确角色、步骤、格式边界、字数上限与 SKIP 退出条件；
3. 代码层强校验与优雅降级：无 API Key、超时、JSON 非法或返回条数不匹配时，无缝退回确定性规则评分，绝不崩流程；
4. 精确追踪 prompt_tokens / completion_tokens 并换算预估人民币成本，支撑企业级成本账单。
"""
from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from typing import Any

from .config import LLMConfig
from .ranking import ScoredItem, heuristic_grade

GRADE_SYSTEM_PROMPT = """# 角色
你是一名服务于企业「AI 自动化情报雷达」的内容价值评审专家。

# 任务步骤
1. 阅读用户给出的编号资讯列表（包含来源、标题、摘要与社区互动信号）。
2. 对每一条独立给出 S / A / B / C 四级评定、归属频道、中文评定理由与一句话核心摘要。

# 评级边界标准（严格遵守）
- S：包含可直接复用的架构方案、开源代码、工作流 SOP、真实业务降本增效数据或可落地变现方法论。
- A：包含值得跟进的新工具、新范式（如 RAG / LLM Wiki / MCP / RPA 自动化）或明确行业洞见。
- B：有参考价值的常规行业动态或产品发布资讯。
- C：纯公关通稿、情绪八卦、无实操价值的短快讯或信息残缺条目。

# 输出格式与失败边界
- 严格输出合法的 JSON 数组，数组长度必须与输入条目数量完全一致且顺序一一对应。
- 每个对象必须包含字段：grade（仅限 "S"/"A"/"B"/"C"）、channel（仅限 "ai"/"media"/"industry"）、reason（<=30字中文）、digest（<=45字中文）。
- 禁止输出任何 Markdown 解释文字或额外寒暄。"""

DISTILL_SYSTEM_PROMPT = """# 角色
你是企业级「LLM Wiki 方法论编译器」，负责将高价值行业情报蒸馏为可复用的结构化 Markdown 知识节点。

# 输出结构（严格按以下 5 节输出）
1. 一级标题：动词开头的技能/方法论名称（例如 `# 用 XX 搭建低成本 XX 自动化流程`）
2. `## 核心结论`（2-3 条可验证要点）
3. `## 关键落地步骤`（编号清单，可直接照做）
4. `## 适用场景与不适用边界`（各列 1-2 条，明确风险点）
5. `## 原文溯源`（列出标题、来源与原始 URL）

# 退出边界（防止强行编造）
- 如果原文摘要信息量过少、缺乏任何可复用的技术/业务方法论，请直接只输出单词 `SKIP`，严禁编造细节。"""


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0
    fallback_batches: int = 0

    def add(self, prompt_t: int, comp_t: int) -> None:
        self.prompt_tokens += int(prompt_t)
        self.completion_tokens += int(comp_t)
        self.calls += 1

    def estimate_cny(self, input_price_per_m: float, output_price_per_m: float) -> float:
        cost = (
            (self.prompt_tokens / 1_000_000.0) * input_price_per_m
            + (self.completion_tokens / 1_000_000.0) * output_price_per_m
        )
        return round(cost, 6)


def extract_json_payload(text: str) -> Any:
    """从模型响应中容错提取 JSON 数组或对象（兼容 ```json 包裹）。"""
    text = (text or "").strip()
    for opener, closer in (("[", "]"), ("{", "}")):
        i, j = text.find(opener), text.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(text[i : j + 1])
            except json.JSONDecodeError:
                continue
    return None


class LLMRouter:
    """OpenAI 兼容接口分层调用器（纯标准库，零额外依赖）。"""

    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg
        self.usage = TokenUsage()
        self.mode = "llm" if cfg.available else "rule_fallback"

    def _chat(self, model: str, messages: list[dict[str, str]], temperature: float = 0.2) -> str:
        payload = json.dumps({
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.cfg.base_url}/chat/completions",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.cfg.api_key}",
                "User-Agent": "OmniRadar/4.5",
            },
        )
        with urllib.request.urlopen(req, timeout=self.cfg.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        u = data.get("usage") or {}
        self.usage.add(u.get("prompt_tokens", 0), u.get("completion_tokens", 0))
        return data["choices"][0]["message"]["content"]

    def grade_batch(self, items: list[ScoredItem]) -> bool:
        """批量调用 fast_model 执行 S/A/B/C 评级；任何校验失败自动回退至规则评分。"""
        if not self.cfg.available or not items:
            self.mode = "rule_fallback"
            return False

        all_ok = True
        bs = max(1, self.cfg.batch_size)
        for start in range(0, len(items), bs):
            chunk = items[start : start + bs]
            lines = []
            for idx, sc in enumerate(chunk):
                sig = " | ".join(sc.signals) if sc.signals else "无"
                lines.append(
                    f"{idx}. 【{sc.item.source}】{sc.item.title} — {sc.item.summary[:120]}（信号：{sig}）"
                )
            try:
                raw = self._chat(
                    self.cfg.fast_model,
                    [
                        {"role": "system", "content": GRADE_SYSTEM_PROMPT},
                        {"role": "user", "content": "\n".join(lines)},
                    ],
                    temperature=0.2,
                )
                arr = extract_json_payload(raw)
                if not isinstance(arr, list) or len(arr) != len(chunk):
                    raise ValueError(f"JSON 数组长度不匹配: got={type(arr).__name__} want={len(chunk)}")
                for sc, g in zip(chunk, arr):
                    grade = str(g.get("grade", "B")).upper()[:1]
                    if grade not in ("S", "A", "B", "C"):
                        grade = "B"
                    ch = str(g.get("channel", sc.channel)).lower()
                    if ch not in ("ai", "media", "industry"):
                        ch = sc.channel
                    sc.grade = grade
                    sc.channel = ch
                    sc.reason = str(g.get("reason", "")).strip() or sc.reason
                    sc.digest = str(g.get("digest", "")).strip() or sc.digest
            except Exception:
                # 单批失败立刻优雅降级至确定性规则评分，绝不中断流水线
                self.usage.fallback_batches += 1
                all_ok = False
                for sc in chunk:
                    sc.grade, sc.reason = heuristic_grade(sc)

        self.mode = "llm" if all_ok else "llm_partial_fallback"
        return all_ok

    def distill_wiki_note(self, sc: ScoredItem) -> str | None:
        """使用 strong_model 将 S/A 级高价值情报编译为结构化 LLM Wiki 笔记；低信息量返回 None。"""
        if not self.cfg.available:
            return None
        try:
            out = self._chat(
                self.cfg.strong_model,
                [
                    {"role": "system", "content": DISTILL_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": (
                            f"标题：{sc.item.title}\n"
                            f"来源：{sc.item.source}\n"
                            f"链接：{sc.item.url}\n"
                            f"评级：{sc.grade}（{sc.reason}）\n"
                            f"摘要：{sc.item.summary[:600]}"
                        ),
                    },
                ],
                temperature=0.2,
            )
            cleaned = (out or "").strip()
            if not cleaned or cleaned.upper().startswith("SKIP"):
                return None
            return cleaned
        except Exception:
            return None
